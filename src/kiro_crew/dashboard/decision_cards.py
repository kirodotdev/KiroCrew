"""Decision cards: a Bot's question for the person, kept by the gateway until it is answered.

A Bot that needs the person to choose between a few answers opens a card from its own
DM thread (the machine route in :mod:`kiro_crew.dashboard.handlers.decision_cards`).
The gateway keeps every open card here, so every dashboard tab, and any later surface,
reads one list (``GET /api/decision-cards``) and hears one event
(:data:`WS_EVENT`) when it changes.

A card holds:

* the words the host draws as text: a title, an optional subtitle, and one to
  :data:`MAX_ANSWERS` answers, each a short label and the reply it sends;
* optionally, a ``body_html`` page the Bot drew (evidence: a table, a before and
  after). ``GET /api/decision-cards/{id}/frame`` returns it as stored, redacted at
  open, and the dashboard draws it from a short allow-list of elements
  (``website/src/decisionCards/CardPageText.tsx``), showing anything else as its
  source text, so nothing in it mounts, runs or loads. No button inside it can send.

Answering is a send into the card's own thread. The browser posts
``POST /api/chat`` with ``origin: "decision_card"`` and the card and answer ids only;
:func:`answer_text_or_refusal` looks the reply text up on the card, checks the card
belongs to the thread the request names, and runs the same checks a Dashboard card's
send gets (:func:`kiro_crew.dashboard.card_send.card_send_refusal`): the owner's
dashboard, an existing crewmate DM thread, the thread idle with NO open approval,
permission prompt or question, the text rules, the rate limit. The one check it
skips is the per-crewmate "one-click sends" preview switch, which governs buttons a
Bot draws itself; a decision card's buttons are drawn by the host from the card's
own answers. The turn is tagged :data:`DECISION_TURN_PREFIX`, carries the card-origin
row mark, and is never an approval.

A card leaves the list when it is answered on the card, when its Bot withdraws it,
or after :data:`CARD_TTL_SECS`. A message the person types into the thread leaves
the cards open: the Bot reads it and withdraws a card the message settles. Two tabs
answering the same card cannot both send: the first reserves it
(:meth:`DecisionCardStore.reserve`) and the second is refused. The reservation is on
disk as ``sending`` before the send runs, and the answer's user row names the card
(:data:`CARD_ID_META_KEY`). A card leaves ``sending`` only on evidence: it is open
again only when chat admission refused the answer before its row was written, and it
is finished only once that row is in the thread's transcript on disk
(:func:`settle_sending`, read after the answer, at startup and when a deferred thread
is built). Anything else keeps it ``sending``, a ``stopped`` receipt included: not
listed, not answerable, and dropped at its normal expiry.

The store writes ``decision-cards/decision_cards.json`` under the data home after
each change, so unanswered cards survive a restart. At the operator's request that
directory is hidden from sandboxed agent code (``HIDDEN`` in every mode); records are
still not trusted as written: every record carries a keyed MAC under a vault subkey
(the vault is ``HIDDEN`` too), through the same signed-file mechanics the change-card
store uses (:mod:`kiro_crew.dashboard.signed_json_store`): a record the gateway did not
write, or one it wrote that was edited since, is dropped on load, and the rest load.
An open that would make the file larger than :data:`STORE_FILE_MAX`, the most a
restart reads back, is refused, so the gateway can always read its own file.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import html as html_lib
import json
import logging
import re
import time
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import signed_json_store
from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_ID_META_KEY,
    DECISION_CARD_OPEN_META_KEY,
)
from kiro_crew.dashboard.decision_cards_gate import (  # noqa: F401 - served from here too
    ANSWER_COMMITTED_KEY,
    ANSWER_OPEN_KEY,
    ANSWER_ORIGIN,
    ANSWER_REQUEST_KEY,
    ANSWER_TRANSCRIPT_KEY,
    ANSWER_UNWRITTEN_KEY,
    CODE_PREVIEW_OFF,
    DECISION_TURN_PREFIX,
    PREVIEW,
    card_gate,
    enabled,
    mark_row,
    note_committed,
    on_preview_change,
    preview_off,
    settle_after,
)
from kiro_crew.dashboard.decision_cards_transcript import transcript_of

logger = logging.getLogger(__name__)

# The preview and the answer's request keys live in the light gate module, so the boot
# and an ordinary chat send never load this one (``decision_cards_gate``). Off, the
# default: every route and the answer origin refuse with ``CODE_PREVIEW_OFF``, no settle
# runs, and the store's file is neither read nor written.


def decision_turn_tag(title: str) -> str:
    """``[Decision card: <title>] ``: the tag an answer's turn opens with.

    The title is the Bot's own stored words coming back, never the person's; square
    brackets in it become round ones so it cannot close the tag early.
    """
    shown = title.replace("[", "(").replace("]", ")")
    return f"[Decision card: {shown}] "


#: The WebSocket event every owner tab gets when the open cards change.
WS_EVENT = "decision_cards_changed"
#: The answer id that sends the card's ``later_send`` text.
LATER_ANSWER_ID = "later"

KINDS = frozenset({"choose", "go", "value", "confirm"})
LOOKS = frozenset({"paper", "ledger", "letter"})
DEFAULT_LOOK = "paper"

#: Who opened a card. Only a Bot's own DM chat may open one today; the kind is stored
#: so a card from another kind of chat needs no migration.
OWNER_BOT = "bot"
OWNER_KINDS = frozenset({OWNER_BOT})
MAX_ANSWERS = 4
TITLE_MAX_CHARS = 120
SUBTITLE_MAX_CHARS = 240
#: A label is measured in display units: a wide character (Chinese, Japanese, Korean,
#: full-width forms, emoji) counts 2, a combining mark, variation selector or joiner 0
#: and any other 1, so 24 units are 24 Latin letters
#: or 12 Chinese characters. A proposal: 12 Chinese characters is what fits the open
#: card's answer button beside its Recommended badge in the approved mock.
LABEL_MAX_CHARS = 24
#: The Bot's own page inside the card.
BODY_MAX_BYTES = 128 * 1024
#: "Recommended" written into an answer's label; the flag says it instead.
_RECOMMENDED_IN_LABEL = re.compile(r"\brecommended\b|推荐", re.IGNORECASE)
#: A widget block opening or closing, in any case: the chat renderer's own tag.
_WIDGET_TAG = re.compile(r"<\s*/?\s*mcwidget\b", re.IGNORECASE)
#: The elements the card page draws (`decisionCards/CardPageText.tsx`); a page holds no
#: other markup. Anything else would reach the person only as its source text, and markup
#: off this list is where a browser and the stdlib parser the credential check uses read
#: a page apart (foreign content, comments, a table moving text out of place), so text
#: split for the check could be joined on screen.
PAGE_ELEMENTS = frozenset(
    {"p", "br", "b", "strong", "i", "em", "ul", "ol", "li", "code", "pre", "a"}
    | {f"h{n}" for n in range(1, 7)}
)
#: An unanswered card leaves the list after this long.
CARD_TTL_SECS = 7 * 24 * 3600
#: The store's own directory under the data home, hidden from sandboxed code
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``); a directory because the write renames a
#: temp sibling into place.
STORE_DIR_LEAF = "decision-cards"
STORE_FILENAME = "decision_cards.json"
STORE_FILE_MAX = 24 * 1024 * 1024
#: The most of :data:`STORE_FILE_MAX` one chat's open cards may take, so one Bot that
#: opens card after card cannot fill the store and refuse every other Bot's open for the
#: cards' lifetime. A proposal (a quarter: about 48 cards with a full page each, against
#: an expected use of about 100 small cards in all); a chat's first card always fits.
BOT_SHARE_MAX = STORE_FILE_MAX // 4
STORE_MAC_PURPOSE = "decision-cards-store-v1"

STATUS_OPEN = "open"
#: A send that names this card is in flight; a second answer is refused meanwhile.
STATUS_SENDING = "sending"
#: Bytes a record grows on disk when its status goes from open to sending.
_SENDING_GROWTH = len(STATUS_SENDING) - len(STATUS_OPEN)

#: Row-meta key naming the card a user row answered. Reserved: a caller's own ``meta``
#: cannot write it (see ``RESERVED_ROW_META_KEYS``). A card still ``sending`` after a
#: restart is settled by whether a row in its thread carries its id.
CARD_ID_META_KEY = DECISION_CARD_ID_META_KEY
CARD_OPEN_META_KEY = DECISION_CARD_OPEN_META_KEY

_CARD_ID_RE = re.compile(r"[0-9a-f]{32}")
_ANSWER_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_MAC_FIELD = signed_json_store.MAC_FIELD
#: A whole-store MAC key used only to measure the file an open would write: every MAC
#: is 64 hex characters whatever the key, so the size is the real file's.
_SIZE_KEY = bytes(32)


class CardError(Exception):
    """A refusal with an HTTP status, a stable code and a message that says how to act."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def response(self) -> web.Response:
        return web.json_response({"error": self.message, "code": self.code}, status=self.status)


def _has_control(text: str) -> bool:
    return any((ord(ch) < 0x20 and ch != "\n") or ord(ch) == 0x7F for ch in text)


def _redact(text: str) -> str:
    """A Bot's words, redacted like any non-human text before anyone is shown them."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _markup_outside_page(html: str) -> str | None:
    """The first markup in *html* the card page does not draw, named, or None."""
    from html.parser import HTMLParser

    for ch in html:
        if ord(ch) == 0x7F or (ord(ch) < 0x20 and ch not in "\n\r\t"):
            return "a control character"
    if "<![" in html:  # a marked section: some CPython 3.12 parsers raise on one, not report it
        return "a declaration"
    found: list[str] = []

    class _Reader(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag not in PAGE_ELEMENTS:
                found.append(f"<{tag}>")

        def handle_endtag(self, tag: str) -> None:
            if tag not in PAGE_ELEMENTS:
                found.append(f"</{tag}>")

        def handle_comment(self, data: str) -> None:
            found.append("an HTML comment")

        def handle_decl(self, decl: str) -> None:
            found.append("a <!...> declaration")

        def unknown_decl(self, data: str) -> None:
            found.append("a <!...> declaration")

        def handle_pi(self, data: str) -> None:
            found.append("a <?...> instruction")

    reader = _Reader(convert_charrefs=True)
    reader.feed(html)
    reader.close()
    # The stdlib parser reads `<!` and `</x y` text its own way; whatever starts like
    # markup it did not report is refused too.
    if not found and re.search(r"<\s*[!?]|<\s*/?\s*(?:svg|math)\b", html, re.IGNORECASE):
        found.append("markup the page does not draw")
    return found[0] if found else None


def _decoded_page_parts(html: str) -> list[str]:
    """What the dashboard shows of *html* once it decodes it: every text node run together
    (an inline tag does not split what is read), and each attribute value on its own.

    ``CardPageText`` parses the page with ``DOMParser``, which decodes character
    references, so a credential written as ``&#65;KIA...`` reads in full there while the
    stored source passes ``_redact``.
    """
    from html.parser import HTMLParser

    text: list[str] = []
    attrs: list[str] = []

    class _Reader(HTMLParser):
        def handle_starttag(self, tag: str, pairs: list[tuple[str, str | None]]) -> None:
            attrs.extend(value for _name, value in pairs if value)

        def handle_startendtag(self, tag: str, pairs: list[tuple[str, str | None]]) -> None:
            self.handle_starttag(tag, pairs)

        def handle_data(self, data: str) -> None:
            text.append(data)

    reader = _Reader(convert_charrefs=True)
    reader.feed(html)
    reader.close()
    # The whole source, decoded, is read as well: what a raw-text element holds reaches
    # the parser undecoded.
    return ["".join(text), *attrs, html_lib.unescape(html)]


def _clean(
    value: Any,
    field: str,
    limit: int,
    *,
    required: bool,
    newlines: bool = False,
    units: bool = False,
) -> str:
    """*value* as a trimmed, redacted string within *limit* characters (with *units*, display
    units: ``display_width``), or a ``CardError``."""
    from kiro_crew.validation import strip_hidden_unicode

    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise CardError(400, "invalid_card", f"{field} must be a string")
    text = strip_hidden_unicode(value).strip()
    if not text:
        if required:
            raise CardError(400, "invalid_card", f"{field} is required")
        return ""
    # Measured as stored: a redaction can make the text longer, and a reply over
    # the limit could never be sent.
    text = _redact(text)
    # Characters are code points (``len`` of the text), so a Chinese or Hindi line
    # counts each character once, not by its UTF-8 bytes. A label counts display units.
    if units:
        size = display_width(text)
        if size > limit:
            raise CardError(
                400,
                "invalid_card",
                f"{field} is {size} units wide; the limit is {limit} (a Chinese, Japanese "
                "or Korean character or an emoji counts 2, a joiner or combining mark 0, "
                "any other character 1). "
                "Shorten it and put the detail in this chat.",
            )
    elif len(text) > limit:
        raise CardError(
            400,
            "invalid_card",
            f"{field} is {len(text)} characters; the limit is {limit}. "
            "Shorten it and put the detail in this chat.",
        )
    if _has_control(text) or (not newlines and "\n" in text):
        raise CardError(400, "invalid_card", f"{field} has control characters")
    return text


def display_width(text: str) -> int:
    """How wide *text* draws, in units: a wide or full-width character or an emoji 2, a
    combining mark, variation selector or joiner 0, any other character 1."""
    n = 0
    for ch in text:
        # A combining mark, a variation selector (U+FE0F) or a joiner adds no width.
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            continue
        cp = ord(ch)
        # The symbol blocks below U+1F000 (U+2190-U+2BFF) hold the text-presentation emoji
        # (❤, ☀, ✔); a dashboard draws them as pictures, two units wide.
        emoji = cp >= 0x1F000 or (0x2190 <= cp <= 0x2BFF and unicodedata.category(ch) == "So")
        n += 2 if unicodedata.east_asian_width(ch) in ("W", "F") or emoji else 1
    return n


def _send_text(value: Any, field: str) -> str:
    from kiro_crew.dashboard.card_send import CARD_MAX_CHARS

    return _clean(value, field, CARD_MAX_CHARS, required=True, newlines=True)


def validate_open(body: Any) -> dict[str, Any]:
    """The card fields of an open request, checked and normalized. Raises ``CardError``."""
    from kiro_crew import dashboard_frame

    if not isinstance(body, dict):
        raise CardError(400, "invalid_body", "body must be a JSON object")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise CardError(400, "invalid_card", f"kind must be a string, one of {sorted(KINDS)}")
    look = body.get("look", DEFAULT_LOOK)
    if not isinstance(look, str) or look not in LOOKS:
        raise CardError(400, "invalid_card", f"look must be a string, one of {sorted(LOOKS)}")
    answers_in = body.get("answers")
    if not isinstance(answers_in, list) or not 1 <= len(answers_in) <= MAX_ANSWERS:
        raise CardError(400, "invalid_card", f"answers must be a list of 1 to {MAX_ANSWERS}")
    answers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, raw in enumerate(answers_in):
        if not isinstance(raw, dict):
            raise CardError(400, "invalid_card", f"answers[{i}] must be an object")
        answer_id = raw.get("id")
        if not isinstance(answer_id, str) or not _ANSWER_ID_RE.fullmatch(answer_id):
            raise CardError(
                400, "invalid_card", f"answers[{i}].id must match {_ANSWER_ID_RE.pattern}"
            )
        if answer_id in seen or answer_id == LATER_ANSWER_ID:
            raise CardError(400, "invalid_card", f"answers[{i}].id {answer_id!r} is taken")
        seen.add(answer_id)
        recommended = raw.get("recommended", False)
        if not isinstance(recommended, bool):
            raise CardError(400, "invalid_card", f"answers[{i}].recommended must be a boolean")
        label = raw.get("label")
        if isinstance(label, str) and _RECOMMENDED_IN_LABEL.search(label):
            # The tray draws the badge from the flag; written into the label it would
            # take the name's room and show twice.
            raise CardError(
                400,
                "invalid_card",
                f"answers[{i}].label names itself recommended. "
                "Take the word out of the label and set recommended: true.",
            )
        answers.append(
            {
                "id": answer_id,
                "label": _clean(
                    raw.get("label"),
                    f"answers[{i}].label",
                    LABEL_MAX_CHARS,
                    required=True,
                    units=True,
                ),
                "send": _send_text(raw.get("send"), f"answers[{i}].send"),
                "recommended": recommended,
            }
        )
    if sum(1 for a in answers if a["recommended"]) > 1:
        raise CardError(400, "invalid_card", "at most one answer can be recommended")
    later = body.get("later_send")
    body_html = body.get("body_html")
    if body_html is not None:
        if not isinstance(body_html, str):
            raise CardError(400, "invalid_card", "body_html must be a string")
        try:
            body_bytes = body_html.encode("utf-8")
        except UnicodeEncodeError:
            raise CardError(400, "invalid_card", "body_html must be valid UTF-8 text") from None
        if len(body_bytes) > BODY_MAX_BYTES:
            raise CardError(
                400,
                "invalid_card",
                f"body_html is over {BODY_MAX_BYTES} bytes; shorten it",
            )
        try:
            dashboard_frame.validate_page(body_html)
        except dashboard_frame.PageError as exc:
            raise CardError(400, "invalid_card", f"body_html: {exc}") from None
        if _WIDGET_TAG.search(body_html):
            # The chat renderer runs a widget block in a scripted frame with the chat's
            # bridges; the card's page is evidence only.
            raise CardError(400, "invalid_card", "body_html cannot hold an <mcwidget> block")
        try:
            outside = _markup_outside_page(body_html)
            decoded = _decoded_page_parts(_redact(body_html)) if outside is None else []
        except ValueError:
            # A character reference past the interpreter's digit limit: no page to read back.
            raise CardError(
                400, "invalid_card", "body_html holds a character reference that cannot be read"
            ) from None
        if outside is not None:
            raise CardError(
                400,
                "invalid_card",
                f"body_html holds {outside}; a page may only use these elements: "
                + ", ".join(sorted(PAGE_ELEMENTS))
                + ", and no comment, declaration or control character",
            )
        # Redaction reads the source; the person reads the decoded page. A secret that only
        # appears once the page is decoded cannot be cut out of the source, so the open is
        # refused rather than shown.
        if any(_redact(part) != part for part in decoded):
            raise CardError(
                400,
                "invalid_card",
                "body_html holds a credential or a private link once its HTML is read. "
                "Take it out of the page, and write characters as plain text, not as "
                "character references.",
            )
    return {
        "kind": kind,
        "look": look,
        "title": _clean(body.get("title"), "title", TITLE_MAX_CHARS, required=True),
        "subtitle": _clean(body.get("subtitle"), "subtitle", SUBTITLE_MAX_CHARS, required=False),
        "answers": answers,
        "later_send": _send_text(later, "later_send") if later is not None else "",
        "body_html": _redact(body_html) if body_html else "",
    }


def valid_card_id(value: object) -> bool:
    return isinstance(value, str) and bool(_CARD_ID_RE.fullmatch(value))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _read_store(path: Path) -> str:
    return signed_json_store.read_capped(path, STORE_FILE_MAX, "decision cards")


def _write_locked(path: Path, payload: str) -> None:
    """The one write of ``decision_cards.json``. Never leaves a file a restart cannot read.

    A payload larger than :data:`STORE_FILE_MAX` (what :func:`_read_store` accepts) is
    refused before the file is touched, as a failed write: ``flush`` keeps the change
    dirty, and a strict flush raises ``checkpoint_failed`` so its caller rolls back.
    """
    if len(payload.encode("utf-8")) > STORE_FILE_MAX:
        raise OSError("decision cards store would exceed its size limit")
    signed_json_store.write_locked(path, payload)


#: Fields the browser's list never carries: the Bot's page is served by its own route.
_LIST_PRIVATE = frozenset(
    {"session_key", "body_html", "status", "created", "expires", "transcript"}
)


#: A store change that names no open: whichever card holds the id now.
ANY_OPEN = object()


def _same_transcript(rec: dict[str, Any], transcript: str) -> bool:
    """Whether *rec* belongs to the thread whose transcript is *transcript* now.

    A card that names none (opened before its thread was on disk) belongs to any.
    """
    return not rec.get("transcript") or rec["transcript"] == transcript


def _same_open(rec: dict[str, Any], open_id: object) -> bool:
    return open_id is ANY_OPEN or rec.get("open_id") == open_id


class DecisionCardStore:
    """Every open decision card this gateway holds, persisted."""

    def __init__(
        self,
        path: Path | None,
        clock: Callable[[], float] = time.time,
        *,
        key: Callable[[], bytes] | None = None,
        vault_dir: Path | None = None,
    ) -> None:
        self._path = path
        #: The data home whose vault holds the MAC key: the store's own directory sits
        #: one level below it, so its parent is not the vault's home.
        self._vault_dir = vault_dir if vault_dir is not None else (path.parent if path else None)
        self._clock = clock
        self._key_source = key
        self._mac_key: bytes | None = None
        self._cards: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._loaded = path is None
        self._seq = 0
        #: Names this store's run of ``_seq``: a gateway that starts again counts from 0
        #: under another epoch, and a tab takes a list from another epoch as the run it
        #: reaches now (:func:`listing`), so a clock set back across a restart is harmless.
        self.epoch = time.time_ns()
        #: The version of what a read can show (:func:`listing`). It rises at every step
        #: that can change :meth:`list_open`: a change or its undo, a write that lands,
        #: an open leaving ``_pending``, the startup read. ``_seq`` cannot be it: an open
        #: takes its number before its write lands, while reads still leave it out.
        #: A card that passes its expiry leaves reads before the sweep bumps this.
        self.view = 0
        self._written_seq = 0
        self._write_lock = asyncio.Lock()
        #: Held across an open and the write that makes it durable, so a concurrent retry
        #: of the same open never acknowledges a card the first one then takes back.
        self.open_lock = asyncio.Lock()
        self._holder: asyncio.Task[Any] | None = None
        #: Opens not yet on disk: no read returns them, so an open whose write then fails
        #: was never shown to anyone (:meth:`open_saved`).
        self._pending: set[str] = set()
        #: Each card's latest change no successful write has carried yet: its number in
        #: ``_seq``. A read shows a card listed here as the file holds it until
        #: :meth:`in_file` says the change is on disk (:meth:`_readable`).
        self._changed: dict[str, int] = {}
        #: The cards the file holds, as the last write that landed (or the startup read)
        #: left them. A read shows a card the file holds as it is here until its own
        #: change is on disk, so a withdrawal or an answer's reservation is shown only
        #: once it is written, under the :attr:`view` that names it.
        self._shown_cards: OrderedDict[str, dict[str, Any]] = OrderedDict()
        #: The cards a send in this process is answering now. Not settled from their
        #: thread until that send has its outcome: a refused one's row may still land.
        self.answering: set[str] = set()

    # ── persistence ──

    def _store_key(self) -> bytes:
        if self._mac_key is None:
            self._mac_key = signed_json_store.derive_key(
                self._key_source, self._vault_dir, STORE_MAC_PURPOSE, "decision card"
            )
        return self._mac_key

    async def warm(self) -> None:
        """Load the persisted cards off the event loop, once. Raises ``CardError`` 503."""
        if self._loaded or self._path is None:
            return
        path = self._path

        def _read() -> tuple[str | None, bytes | None]:
            try:
                text = _read_store(path)
            except FileNotFoundError:
                return None, None
            return text, self._store_key() if text else None

        try:
            text, key = await asyncio.to_thread(_read)
        except Exception:
            logger.warning("decision cards store unavailable; will retry", exc_info=True)
            raise CardError(
                503, "store_unavailable", "the decision cards cannot be read right now"
            ) from None
        if self._loaded:
            return
        if text and key is not None:
            self._load_text(text, key)
        self._loaded = True
        self._shown_cards = self._snapshot()
        self.view += 1

    def _load_text(self, text: str, key: bytes) -> None:
        try:
            raw = json.loads(text)
        except ValueError:
            logger.warning("decision cards store unreadable; starting empty")
            return
        cards = raw.get("cards") if isinstance(raw, dict) else None
        if not isinstance(cards, list):
            return
        dropped = 0
        for item in cards:
            rec = signed_json_store.verified(key, item)
            if rec is None or not valid_card_id(rec.get("card_id")):
                dropped += 1
                continue
            # A send in flight when the gateway stopped never reported back. It stays
            # ``sending`` until its answer row is found on disk (:func:`settle_sending`).
            if rec.get("status") != STATUS_SENDING:
                rec["status"] = STATUS_OPEN
            self._cards[rec["card_id"]] = rec
        if dropped:
            logger.warning("decision cards store: dropped %d record(s) it did not write", dropped)

    def _snapshot(self) -> OrderedDict[str, dict[str, Any]]:
        return OrderedDict((cid, copy.deepcopy(rec)) for cid, rec in self._cards.items())

    def _serialize(self, key: bytes) -> str:
        signed = []
        for rec in self._cards.values():
            # ``sending`` is kept: a restart must not offer an answered card again.
            signed.append({**rec, _MAC_FIELD: signed_json_store.record_mac(key, rec)})
        return json.dumps({"version": 1, "cards": signed}, ensure_ascii=False)

    @contextlib.asynccontextmanager
    async def changing(self) -> AsyncIterator[None]:
        """Hold :attr:`open_lock` for one change and the write handed to ``flush``."""
        async with self.open_lock:
            self._holder = asyncio.current_task()
            try:
                yield
            finally:
                self._holder = None

    def _change(self, card_id: str, mark: int | None = None) -> None:
        """Record a change to *card_id* (a new number, or *mark* put back by an undo).

        Every change to a card goes through here, and only inside :meth:`changing`.
        """
        assert self._holder is asyncio.current_task(), "a decision card changed unlocked"
        # A card the file holds is read from the file's copy until this is written, and
        # the write that lands moves the version: a read never pairs a newer version
        # with what it showed before.
        if card_id not in self._shown_cards:
            self.view += 1
        if mark is None:
            self._seq += 1
            self._changed[card_id] = self._seq
        elif mark:
            self._changed[card_id] = mark
        else:
            self._changed.pop(card_id, None)

    def in_file(self, seq: int) -> bool:
        """Whether the change numbered *seq* is in the file: a successful write carried it.

        The one answer to that question. A caller whose write failed asks it before it
        rolls memory back (:meth:`_save`), and a read or a publish shows a card only once
        its latest change is in the file (:meth:`_readable`, :meth:`held_back`).
        """
        return seq <= self._written_seq

    async def flush(self, *, strict: bool = False) -> bool:
        """Write the current state if it changed. True once it is on disk.

        A failed write is logged and the state stays dirty, so the next flush writes it.
        With *strict* it raises ``CardError`` 503: the caller is about to tell someone
        the change was made and must not.
        """
        target = self._seq
        if self._path is None or self.in_file(target):
            return True
        async with self._write_lock:
            # A write that ran while this one waited may already hold every change.
            if self.in_file(target):
                return True
            try:
                key = await asyncio.to_thread(self._store_key)
                # Read with the state it names, after the await: a change made while the
                # key was read is in this payload, so its own flush finds it written.
                seq = self._seq
                snap = self._snapshot()
                payload = self._serialize(key)
                await asyncio.to_thread(_write_locked, self._path, payload)
            except Exception:
                logger.warning("could not persist decision cards", exc_info=True)
                if strict:
                    raise CardError(
                        503, "checkpoint_failed", "the decision card could not be saved"
                    ) from None
                return False
            self._written_seq = max(self._written_seq, seq)
            self._shown_cards = snap
            self.view += 1
            self._changed = {c: n for c, n in self._changed.items() if not self.in_file(n)}
            return True

    async def _save(self, card_id: str, undo: Callable[[], None] | None) -> None:
        """Make *card_id*'s latest change durable, or run *undo* and raise ``checkpoint_failed``.

        A change a successful write carried (this one, or one that ran while this one
        waited) is in the file: it is kept and this returns, whatever a later write did.
        """
        mark = self._changed.get(card_id, 0)
        try:
            await self.flush(strict=True)
        except CardError:
            if self.in_file(mark):
                return
            # A later change to this card (a withdrawal of one being answered) replaced
            # this one: undoing it would bring that card back.
            if undo is not None and self._changed.get(card_id) == mark:
                undo()
            raise

    def _put_back(
        self, card_id: str, rec: dict[str, Any] | None, mark: int, after: str | None = None
    ) -> None:
        """Undo a change no write carried: the card as it was, and its change number.

        A card the change removed goes back to its place: right after *after*, the card
        it followed (or first when it followed none), so the list keeps its oldest-first
        order.
        """
        self._change(card_id, mark)
        self._pending.discard(card_id)
        if rec is None:
            self._cards.pop(card_id, None)
            return
        back = card_id not in self._cards
        self._cards[card_id] = rec
        if not back:
            return
        if after is None:
            self._cards.move_to_end(card_id, last=False)
            return
        if after not in self._cards:
            return
        # Every card that stood after *after* moves behind the restored one.
        tail = list(self._cards)[list(self._cards).index(after) + 1 :]
        for cid in tail:
            if cid != card_id:
                self._cards.move_to_end(cid)

    def held_back(self) -> bool:
        """Whether memory holds a change the file does not."""
        return any(not self.in_file(n) for n in self._changed.values())

    # ── changes ──

    def _sweep(self) -> bool:
        """Drop expired cards, ``sending`` ones included. True when one was dropped.

        A ``sending`` card whose thread never shows its answer leaves at the same
        time an unanswered one does.
        """
        now = self._clock()
        gone = [cid for cid, rec in self._cards.items() if rec["expires"] <= now]
        for cid in gone:
            del self._cards[cid]
            self._change(cid)
        return bool(gone)

    def open_card(
        self,
        *,
        slot_key: str,
        owner_kind: str,
        owner_name: str,
        session_key: str,
        fields: dict[str, Any],
        card_id: str | None = None,
        pending: bool = False,
        transcript: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Add a card for the chat *slot_key*: ``(record, created)``. Raises ``CardError``.

        *owner_kind* is one of :data:`OWNER_KINDS`, *owner_name* the Bot's member name.
        With *pending* a new card stays out of every read until its write lands (:meth:`open_saved`).

        ``created`` is False for a retried open whose card is already there.
        """
        self._sweep()
        if card_id is not None:
            existing = self._cards.get(card_id)
            if existing is not None:
                if existing["slot"] != slot_key:
                    raise CardError(409, "card_id_conflict", "card_id in use")
                # A retried open whose reply was lost: the card is already there.
                return existing, False
        if owner_kind not in OWNER_KINDS:
            raise CardError(
                400, "invalid_owner", f"owner_kind must be one of {sorted(OWNER_KINDS)}"
            )
        now = self._clock()
        rec = {
            "card_id": card_id or uuid.uuid4().hex,
            "slot": slot_key,
            "owner_kind": owner_kind,
            "owner_name": owner_name,
            "session_key": session_key,
            **copy.deepcopy(fields),
            "created": now,
            "expires": now + CARD_TTL_SECS,
            "status": STATUS_OPEN,
            # Names this open of the card: a Bot that withdraws a card and opens it again
            # under the same id makes a new one (:meth:`reserve_saved`).
            "open_id": uuid.uuid4().hex,
        }
        if transcript:
            # The thread's transcript as it was when the Bot asked (:func:`transcript_of`).
            rec["transcript"] = transcript
        self._cards[rec["card_id"]] = rec
        # The file this open would write must fit what a restart reads back
        # (STORE_FILE_MAX), or the gateway would refuse its own checkpoint. Measured as
        # if every open card were already being answered: ``reserve`` writes the longer
        # status later, with no admission check of its own.
        try:
            size = len(self._serialize(_SIZE_KEY).encode("utf-8")) + _SENDING_GROWTH * sum(
                1 for card in self._cards.values() if card["status"] == STATUS_OPEN
            )
        except UnicodeEncodeError:
            # A lone surrogate: text no file can hold, so no card can carry it.
            del self._cards[rec["card_id"]]
            raise CardError(400, "invalid_card", "the card has text that cannot be saved") from None
        if size > STORE_FILE_MAX:
            del self._cards[rec["card_id"]]
            raise CardError(
                409,
                "decision_card_limit",
                "the open decision cards are too large to save together; "
                "withdraw one or shrink body_html before opening another",
            )
        own = [c for c in self._cards.values() if c["slot"] == slot_key]
        # Measured as the file stores a card (UTF-8, not escaped), so a chat that writes
        # Chinese gets the same quarter as one that writes English.
        share = sum(len(json.dumps(c, ensure_ascii=False).encode("utf-8")) for c in own)
        if len(own) > 1 and share > BOT_SHARE_MAX:
            del self._cards[rec["card_id"]]
            raise CardError(
                409,
                "decision_card_bot_limit",
                "this chat's open decision cards use its share of the store; "
                "withdraw one of them or shrink body_html before opening another",
            )
        if pending:
            self._pending.add(rec["card_id"])
        self._change(rec["card_id"])
        return rec, True

    async def open_saved(self, **fields: Any) -> tuple[dict[str, Any], bool]:
        """:meth:`open_card`, on disk before it returns (``checkpoint_failed`` if not).

        Held under :attr:`open_lock`, and no read shows the card until its write lands.
        """
        async with self.changing():
            card_id = str(fields.get("card_id") or "")
            before = (self._cards.get(card_id), self._changed.get(card_id, 0))
            rec, created = self.open_card(pending=True, **fields)
            cid = rec["card_id"]
            await self._save(cid, (lambda: self._put_back(cid, *before)) if created else None)
            self._pending.discard(cid)
            self.view += 1
            return rec, created

    def _visible(self, card_id: str) -> dict[str, Any] | None:
        return None if card_id in self._pending else self._cards.get(card_id)

    def withdraw(self, card_id: str, slot_key: str, transcript: str = "") -> dict[str, Any] | None:
        """Remove *slot_key*'s own card *card_id*, open or ``sending``; return it, or ``None``.

        A card a restart left ``sending`` is not reopened, since a Shared Crew restart
        note can still write its answer row (``host_hooks._deliver``); its Bot sees it
        in its list and takes it back here.
        """
        rec = self._visible(card_id)
        if rec is None or rec["slot"] != slot_key or not _same_transcript(rec, transcript):
            return None
        del self._cards[card_id]
        self._change(card_id)
        return rec

    async def withdraw_saved(
        self, card_id: str, slot_key: str, transcript: str = ""
    ) -> dict[str, Any] | None:
        """:meth:`withdraw`, on disk before it returns; a failed write puts the card back.

        Held under :attr:`open_lock`, so no open takes the room it left until it settled.
        """
        async with self.changing():
            mark = self._changed.get(card_id, 0)
            ids = list(self._cards)
            after = (
                ids[ids.index(card_id) - 1] if card_id in ids and ids.index(card_id) > 0 else None
            )
            rec = self.withdraw(card_id, slot_key, transcript)
            if rec is not None:
                await self._save(card_id, lambda: self._put_back(card_id, rec, mark, after))
            return rec

    def get_open(self, card_id: object) -> dict[str, Any] | None:
        """The open card *card_id*, or ``None`` (unknown, expired, or a send in flight)."""
        rec = self.get(card_id)
        return rec if rec is not None and rec["status"] == STATUS_OPEN else None

    def get(self, card_id: object) -> dict[str, Any] | None:
        """The card *card_id* in any status, unless it has expired. Changes nothing."""
        if not (isinstance(card_id, str) and valid_card_id(card_id)):
            return None
        rec = self._visible(card_id)
        return rec if rec is not None and rec["expires"] > self._clock() else None

    def reserve(self, card_id: str) -> None:
        self._cards[card_id]["status"] = STATUS_SENDING
        self._change(card_id)

    async def reserve_saved(
        self, card_id: str, expected: dict[str, Any] | None = None
    ) -> bool | None:
        """:meth:`reserve`, on disk before it returns; a failed write leaves it open.

        Once :attr:`open_lock` is held: False when the card is being answered, ``None``
        when it is gone (withdrawn or expired meanwhile, or, with *expected*, replaced by
        a card the Bot opened again under the same id). Held as a withdrawal is, so
        neither can undo over the other's failed write.
        """
        async with self.changing():
            # One open of a card is named by ``open_id``: an undo puts back a copy of the
            # same open, a reopening under the same id is a new one.
            live = self._cards.get(card_id)
            if expected is not None and (
                live is None or live.get("open_id") != expected.get("open_id")
            ):
                return None
            if self.get_open(card_id) is None:
                return None if self.get(card_id) is None else False
            before = (dict(self._cards[card_id]), self._changed.get(card_id, 0))
            self.reserve(card_id)
            await self._save(card_id, lambda: self._put_back(card_id, *before))
            return True

    def release(self, card_id: str, open_id: object = ANY_OPEN, *, renew: bool = False) -> bool:
        """Chat admission refused the answer before its row was written: open again.

        True when it changed. The only way out of ``sending`` other than
        :meth:`finish`. *open_id* is the open the refused answer reserved: a card the
        Bot opened again under its id since then, and another tab reserved, stays.
        *renew*: the answer's row was not known to reach disk, though a write of it
        may have, so the card opens under a new ``open_id`` that such a row cannot settle.
        """
        rec = self._cards.get(card_id)
        if rec is None or rec["status"] != STATUS_SENDING or not _same_open(rec, open_id):
            return False
        rec["status"] = STATUS_OPEN
        if renew:
            rec["open_id"] = uuid.uuid4().hex
        self._change(card_id)
        return True

    def finish(self, card_id: str, open_id: object = ANY_OPEN) -> bool:
        """The answer's row is on disk in its thread: remove the card. True when it was there.

        *open_id* is the open that row answers: a card the Bot opened again under its
        id since then is a new one and stays.
        """
        rec = self._cards.get(card_id)
        if rec is None or not _same_open(rec, open_id):
            return False
        del self._cards[card_id]
        self._change(card_id)
        return True

    def is_sending(self, card_id: str) -> bool:
        rec = self._cards.get(card_id)
        return rec is not None and rec["status"] == STATUS_SENDING

    def sending(self) -> list[dict[str, Any]]:
        """The cards whose answer may be in their thread and is not known to be on disk."""
        return [rec for rec in self._cards.values() if rec["status"] == STATUS_SENDING]

    # ── reads ──

    def public(self, rec: dict[str, Any]) -> dict[str, Any]:
        out = {k: copy.deepcopy(v) for k, v in rec.items() if k not in _LIST_PRIVATE}
        out["has_body"] = bool(rec.get("body_html"))
        out["has_later"] = bool(rec.get("later_send"))
        out["created_at"] = _iso(rec["created"])
        out["expires_at"] = _iso(rec["expires"])
        return out

    def _readable(self) -> list[dict[str, Any]]:
        """The cards a read may show, oldest first.

        A card the file holds shows as the file has it while a change to it is not on
        disk (:attr:`_shown_cards`); a card it never held shows from memory once it is
        not ``_pending``.
        """
        held: list[dict[str, Any]] = []
        for cid, filed in self._shown_cards.items():
            live = self._cards.get(cid)
            if cid in self._changed:
                held.append(filed)
            elif live is not None:
                held.append(live)
        fresh = [
            rec
            for cid, rec in self._cards.items()
            if cid not in self._shown_cards and cid not in self._pending
        ]
        return held + fresh

    def unsaved(self, card_id: object) -> bool:
        """Whether *card_id* is a card the file holds with a change not on disk yet."""
        return (
            isinstance(card_id, str) and card_id in self._shown_cards and card_id in self._changed
        )

    def get_shown(self, card_id: object) -> dict[str, Any] | None:
        """The card *card_id* as a read shows it (:meth:`_readable`), unless it has expired."""
        if not (isinstance(card_id, str) and valid_card_id(card_id)):
            return None
        rec = next((r for r in self._readable() if r["card_id"] == card_id), None)
        return rec if rec is not None and rec["expires"] > self._clock() else None

    def list_for_bot(self, slot_key: str, transcript: str = "") -> list[dict[str, Any]]:
        """*slot_key*'s own cards, open or being answered, oldest first, for its Bot.

        *transcript* is the thread's transcript now (:func:`transcript_of`): a card a
        deleted chat of the same name opened is not this chat's.
        """
        now = self._clock()
        return [
            {
                "card_id": rec["card_id"],
                "title": rec["title"],
                "kind": rec["kind"],
                "status": rec["status"],
                "age_secs": max(0, int(now - rec["created"])),
                "created_at": _iso(rec["created"]),
                "expires_at": _iso(rec["expires"]),
            }
            for rec in self._readable()
            if rec["slot"] == slot_key
            and rec["expires"] > now
            and _same_transcript(rec, transcript)
        ]

    def list_open(self, slots: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Every open card, oldest first; *slots* filters on the thread's slot key.

        A read: an expired card is left out, and :func:`publish` drops it.
        """
        now = self._clock()
        return [
            self.public(rec)
            for rec in self._readable()
            if rec["status"] == STATUS_OPEN
            and rec["expires"] > now
            and (slots is None or slots(rec["slot"]))
        ]

    def next_expiry(self) -> float | None:
        """When the next card expires; the sweep drops every card at its expiry."""
        return min((rec["expires"] for rec in self._cards.values()), default=None)


def store_for(state: Any) -> DecisionCardStore:
    """The one store attached to this gateway's dashboard state."""
    store = getattr(state, "_decision_card_store", None)
    if not isinstance(store, DecisionCardStore):
        from kiro_crew.config.loader import config_dir

        home = Path(config_dir())
        store = DecisionCardStore(home / STORE_DIR_LEAF / STORE_FILENAME, vault_dir=home)
        state._decision_card_store = store
    return store


def _row_epoch(row: dict[str, Any]) -> float:
    """A transcript row's ``ts`` as epoch seconds; +inf when it has none that parses."""
    try:
        return datetime.fromisoformat(str(row.get("ts"))).timestamp()
    except (TypeError, ValueError):
        return float("inf")


def _answer_on_disk(
    log: Any, history_key: str, card_id: str, since: float, open_id: str | None = None
) -> bool:
    """Whether the transcript *history_key* on disk holds the user row answering *card_id*.

    Blocking: run off the loop. Reads newest first and stops at the first row older
    than *since* (the card's creation), so an old thread is not read whole. When the
    live files run out first, size rotation has archived rows since the card opened,
    and the answer may be among them: the archives are read too.

    A card with an ``open_id`` is told apart by it, not by time, so its cutoff is
    a card's lifetime earlier: a clock that stepped back after the card opened still
    finds the answer under the rows written after it.
    shortcut: a step back of more than ``CARD_TTL_SECS`` still misses it; record the
    answer row's position at reservation if that is ever seen.
    """
    if open_id:
        since -= CARD_TTL_SECS

    def consume(rows: Any) -> bool | None:
        """True: found. False: passed *since* without it. None: the rows ran out."""
        for row in rows:
            if not isinstance(row, dict):
                continue
            meta = row.get("meta")
            if (
                row.get("role") == "user"
                and isinstance(meta, dict)
                and meta.get(CARD_ID_META_KEY) == card_id
                # The open it answered: a card the Bot withdrew and opened again under
                # this id is a new one, and an answer to the old one (or a row that
                # names no open) does not settle it. A card with no open_id predates it.
                and meta.get(CARD_OPEN_META_KEY) == open_id
            ):
                return True
            if _row_epoch(row) < since:
                return False
        return None

    found = log.read_newest_first(history_key, consume, chained=True)
    if found:
        return True
    if log.chain_mid_rotation(history_key):
        # A later member of the chain rotated: its archive is newer than the members
        # before it, so the live files alone are not newest first. Read it all.
        return bool(consume(reversed(log.read_messages_chained_full(history_key))))
    if found is None:
        found = consume(reversed(log.read_rotated_messages_chained(history_key)))
    return bool(found)


async def _landed(state: Any, rec: dict[str, Any]) -> bool | None:
    """Whether *rec*'s answer row is durable in its thread's transcript.

    False when it is not there (or there is no transcript store); None when it cannot
    be told (an unreadable file). Either way a ``sending`` card stays and is read
    again; an answer is refused on None, since the first one may be on disk.
    A thread whose tab is not built (a restart deferred it) is read from disk too.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    log = getattr(state, "conversation_log", None)
    if log is None:
        return False
    slot = state.get_slot(rec["slot"])
    key = slot_history_key(slot) if slot is not None else str(rec.get("session_key") or "")
    if not key:
        return False
    try:
        # A second of slack for the row's ts, which is floored on the transcript's tail.
        return await asyncio.to_thread(
            _answer_on_disk,
            log,
            key,
            rec["card_id"],
            float(rec["created"]) - 1.0,
            rec.get("open_id"),
        )
    except Exception:
        logger.warning("decision card %s: thread unreadable", rec["card_id"], exc_info=True)
        return None


async def settle_sending(state: Any) -> bool:
    """Finish every ``sending`` card whose answer row is on disk. True while any is left.

    Evidence only: a card is never opened again from here. A card whose row is not
    found stays ``sending`` (not listed, not answerable) until it shows up or the
    card expires.
    """
    # Turned off since this was scheduled: read nothing and stop. A card left
    # ``sending`` is not listed either way; the next answer or start with the preview
    # on settles it.
    if not await asyncio.to_thread(enabled):
        return False
    store = store_for(state)
    try:
        await store.warm()
    except CardError:
        return True
    if getattr(state, "slot_list_rebuilding", False):
        # The restore puts the tabs back first, as the Bot feed's restart read waits.
        await state.startup_tabs_rebuilt.wait()
    landed = [
        rec
        for rec in store.sending()
        if rec["card_id"] not in store.answering and await _landed(state, rec)
    ]
    due = store.next_expiry()
    # ``held_back``: a change made while the preview was off (a refused answer's
    # release) or whose retry timer fired then is written and told now.
    if landed or store.held_back() or (due is not None and due <= store._clock()):
        await publish(
            state,
            lambda: [
                store.finish(rec["card_id"], rec.get("open_id"))
                for rec in landed
                if store.is_sending(rec["card_id"]) and rec["card_id"] not in store.answering
            ],
        )
    else:
        # The cards a restart read back expire with nothing else changing: the tabs
        # still have to be told then.
        _arm_expiry(state)
    return bool(store.sending())


#: The first read after an answer: one dirty-slot flush (5 s) and a margin.
_SETTLE_FIRST_SECS = 6.0
#: The longest wait between two reads of a card still ``sending``.
_SETTLE_MAX_SECS = 300.0


def schedule_settle(state: Any, delay: float = _SETTLE_FIRST_SECS) -> None:
    """Run :func:`settle_sending` after *delay* seconds, then again, slower, while any is left.

    Called after an answer's row was written, at startup once the tabs are rebuilt,
    and when a thread the startup deferred is built. Nothing is scheduled while the
    preview is off.
    """
    if not enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    old = getattr(state, "_decision_card_settle_timer", None)
    if old is not None:
        old.cancel()
    _arm_settle(state, loop, delay, _SETTLE_FIRST_SECS)


def _arm_settle(
    state: Any, loop: asyncio.AbstractEventLoop, delay: float, next_delay: float
) -> None:
    def fire() -> None:
        state._decision_card_settle_timer = None
        task = loop.create_task(_settle_and_rearm(state, next_delay))
        _keep.add(task)
        task.add_done_callback(_keep.discard)

    state._decision_card_settle_timer = loop.call_later(delay, fire)


async def _settle_and_rearm(state: Any, delay: float) -> None:
    try:
        left = await settle_sending(state)
    except Exception:
        logger.warning("settling decision cards failed; will retry", exc_info=True)
        left = True
    # A newer schedule_settle armed its own timer meanwhile: that one runs instead.
    if left and getattr(state, "_decision_card_settle_timer", None) is None:
        loop = asyncio.get_running_loop()
        _arm_settle(state, loop, delay, min(delay * 2, _SETTLE_MAX_SECS))


async def ready(state: Any) -> DecisionCardStore:
    """The store, loaded. Raises ``CardError`` 503 when the file cannot be read.

    Writes nothing: a card a restart left ``sending`` is settled by
    :func:`settle_sending`, never on a read.
    """
    store = store_for(state)
    await store.warm()
    return store


def listing(state: Any) -> dict[str, Any]:
    """The open cards with the version that names them: ``epoch`` and ``seq``.

    ``seq`` is :attr:`DecisionCardStore.view`. Read in one step, with no await between,
    so the version names exactly this list. A tab keeps the newest list it has been
    given, from ``GET /api/decision-cards`` or a ``decision_cards_changed`` frame: one
    from another epoch, or a higher ``seq`` in the same one, so a read that answers late
    never puts back an older list.
    """
    store = store_for(state)
    return {"epoch": store.epoch, "seq": store.view, "cards": store.list_open()}


def open_cards(state: Any) -> list[dict[str, Any]]:
    """Every open card, whether or not its Bot's tab is open in this gateway right now.

    A restart restores a Bot's tab only once someone opens it, and the card must show
    before that. The answer opens the tab first (``POST /api/members/{slug}/thread``).
    """
    return store_for(state).list_open()


#: How long a failed write waits before it is tried again.
_FLUSH_RETRY_SECS = 5.0


async def publish(state: Any, change: Callable[[], Any] | None = None) -> None:
    """Persist the store, then tell every owner tab the open cards.

    A change that could not be saved is tried again shortly, so an answered or
    withdrawn card does not come back after a restart, and the tabs are not told of it
    until it is written: the retry publishes it once its write lands. A failure whose
    rollback left memory as the file holds it is told at once. A timer that fires after
    the preview was turned off writes nothing; the change is written on the next
    publish once it is on again.
    """
    on = await asyncio.to_thread(enabled)
    store = store_for(state)
    # *change* and the write that carries it hold the store's lock (:meth:`changing`).
    async with store.changing():
        if change is not None:
            change()
        if not on:
            return
        # Expired cards are dropped here, on the write path, never on a read.
        store._sweep()
        flushed = await store.flush()
    if not flushed:
        _retry_flush(state)
    _arm_expiry(state)
    if not flushed and store.held_back():
        return
    try:
        state.broadcast_ws_owners(WS_EVENT, listing(state))
    except Exception:
        logger.debug("decision cards broadcast failed", exc_info=True)


def _arm_expiry(state: Any) -> None:
    """Publish again when the soonest card expires, so open tabs drop it on time."""
    store = store_for(state)
    old = getattr(state, "_decision_card_expiry_timer", None)
    if old is not None:
        old.cancel()
        state._decision_card_expiry_timer = None
    due = store.next_expiry()
    if due is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    delay = max(1.0, due - store._clock() + 0.5)

    def fire() -> None:
        state._decision_card_expiry_timer = None
        task = loop.create_task(publish(state))
        _keep.add(task)
        task.add_done_callback(_keep.discard)

    state._decision_card_expiry_timer = loop.call_later(delay, fire)


_keep: set["asyncio.Task[None]"] = set()


def _retry_flush(state: Any) -> None:
    """Try the write again soon; one pending retry per gateway, however many changes failed."""
    if getattr(state, "_decision_card_retry_timer", None) is not None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    def fire() -> None:
        state._decision_card_retry_timer = None
        task = loop.create_task(publish(state))
        _keep.add(task)
        task.add_done_callback(_keep.discard)

    state._decision_card_retry_timer = loop.call_later(_FLUSH_RETRY_SECS, fire)


# ── the answer, inside POST /api/chat ──


def claimed_answer(body: dict) -> tuple[Any, Any, Any] | None:
    """``(card_id, answer_id, open_id)`` for a ``POST /api/chat`` body that answers a card.

    ``open_id`` is the open the person saw, from the list. ``None`` for any other body.
    """
    if body.get("origin") != ANSWER_ORIGIN:
        return None
    decision = body.get("decision")
    if not isinstance(decision, dict):
        return ("", "", None)
    return (decision.get("card_id"), decision.get("answer_id"), decision.get("open_id"))


def _refuse(request: web.Request, slot: Any, status: int, code: str, error: str) -> web.Response:
    from kiro_crew.dashboard import card_send

    refusal = web.json_response({"error": error, "code": code}, status=status)
    card_send._audit(request, slot, refusal)
    return refusal


async def answer_text_or_refusal(
    request: web.Request, state: Any, slot: Any, claimed: tuple[Any, Any, Any]
) -> str | web.Response:
    """The reply text for *claimed*, with the card reserved, or the refusal to return.

    *slot* is the thread the request names, looked up without creating it.
    """
    from kiro_crew.dashboard import card_send

    card_id, answer_id, seen_open = claimed
    try:
        store = await ready(state)
    except CardError as exc:
        return exc.response()
    rec = store.get_open(card_id)
    if rec is None and store.unsaved(card_id):
        # A withdrawal or a reservation still being written holds the lock; a refusal
        # waits for its outcome, since a failed write puts the card back open.
        async with store.open_lock:
            rec = store.get_open(card_id)
    if rec is None:
        if valid_card_id(card_id) and store.get(card_id) is not None:
            return _refuse(
                request, slot, 409, "decision_card_answering", "this card is being answered"
            )
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    if rec.get("open_id") and seen_open != rec["open_id"]:
        # The Bot opened another card under this id since the list was read.
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    if slot is None or slot.key != rec["slot"]:
        return _refuse(
            request,
            slot,
            403,
            "card_target_invalid",
            "a decision card can only answer into the chat that opened it",
        )
    if rec.get("transcript"):
        # Read under the key the card was opened with, so the two reads name one file.
        now = await transcript_of(state, str(rec.get("session_key") or ""))
        if now is None:
            return _refuse(
                request,
                slot,
                503,
                "checkpoint_failed",
                "the decision card's thread could not be read",
            )
        if now != rec["transcript"]:
            # The chat that asked was deleted, and this one took its name: the answer
            # is not this chat's, and the card goes with the chat it belonged to.
            await publish(state, lambda: store.finish(rec["card_id"], rec.get("open_id")))
            return _refuse(
                request, slot, 404, "decision_card_not_found", "this card is no longer open"
            )
    if answer_id == LATER_ANSWER_ID and rec.get("later_send"):
        text = rec["later_send"]
    else:
        text = next((a["send"] for a in rec["answers"] if a["id"] == answer_id), "")
    if not text:
        return _refuse(request, slot, 400, "decision_answer_invalid", "no such answer on this card")
    # A card already answered in its thread (an old copy of the store brought it back
    # open) settles here instead of sending its answer a second time.
    landed = await _landed(state, rec)
    if landed is None:
        return _refuse(
            request, slot, 503, "checkpoint_failed", "the decision card's thread could not be read"
        )
    if landed:
        await publish(state, lambda: store.finish(rec["card_id"], rec.get("open_id")))
        return _refuse(
            request, slot, 409, "decision_card_answered", "this card was already answered"
        )
    refusal = await card_send.card_send_refusal(request, state, slot, text, require_opt_in=False)
    if refusal is not None:
        return refusal
    # On disk as ``sending`` before the send runs: a restart mid-send then settles the
    # card from its thread (:func:`ready`) instead of offering it again. Checked again
    # under the lock: a second tab may have reserved it during the awaits above.
    try:
        # The card read above, not one the Bot opened again under its id meanwhile.
        reserved = await store.reserve_saved(rec["card_id"], rec)
    except CardError as exc:
        # A tab that listed the cards meanwhile saw it taken: tell it the card is open.
        await publish(state)
        return _refuse(request, slot, exc.status, exc.code, exc.message)
    if reserved is None:
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    if not reserved:
        return _refuse(request, slot, 409, "decision_card_answering", "this card is being answered")
    # Until :func:`after_chat_send` has this send's outcome.
    store.answering.add(rec["card_id"])
    request[ANSWER_REQUEST_KEY] = rec["card_id"]
    request[ANSWER_OPEN_KEY] = rec.get("open_id")
    request[ANSWER_TRANSCRIPT_KEY] = rec.get("transcript") or ""
    return text


async def answer_gate(
    request: web.Request, state: Any, slot: Any, body: dict
) -> tuple[bool, str, str | web.Response]:
    """``(True, tag, text or refusal)`` for a ``POST /api/chat`` body that answers a card.

    Reached from ``decision_cards_gate.card_gate`` once the preview is on. The tag names
    the card by its title (:func:`decision_turn_tag`).
    """
    claimed = claimed_answer(body)
    assert claimed is not None
    answer = await answer_text_or_refusal(request, state, slot, claimed)
    rec = store_for(state).get(request.get(ANSWER_REQUEST_KEY))
    tag = decision_turn_tag(rec["title"]) if rec is not None else DECISION_TURN_PREFIX
    return True, tag, answer


async def after_chat_send(request: web.Request, resp: web.StreamResponse | None) -> None:
    """Settle a decision answer once ``POST /api/chat`` answered.

    *resp* ``None`` means the send raised. The response is never read: a reserved
    card is open again only when chat admission refused it before its row was written
    (no :func:`note_committed`). Once that mark is set the row is in the thread,
    whatever the response says (a ``stopped`` receipt included: under Pause all a
    Resume still delivers it), so the card stays ``sending`` until that row is on disk
    (:func:`schedule_settle`).
    """
    card_id = request.get(ANSWER_REQUEST_KEY)
    if card_id is None:
        return
    state = request.app["state"]
    store = store_for(state)
    try:
        if not request.get(ANSWER_COMMITTED_KEY):
            # Written open again, so a refused send leaves no durable ``sending``.
            open_id = request.get(ANSWER_OPEN_KEY)
            renew = bool(request.get(ANSWER_UNWRITTEN_KEY))
            await publish(state, lambda: store.release(card_id, open_id, renew=renew))
        else:
            # Not listed while ``sending``: tell the tabs, then wait for the row.
            schedule_settle(state)
            await publish(state)
    finally:
        store.answering.discard(card_id)


__all__ = [
    "ANSWER_ORIGIN",
    "CARD_ID_META_KEY",
    "CARD_TTL_SECS",
    "CODE_PREVIEW_OFF",
    "DECISION_TURN_PREFIX",
    "KINDS",
    "LATER_ANSWER_ID",
    "LOOKS",
    "MAX_ANSWERS",
    "OWNER_BOT",
    "OWNER_KINDS",
    "PREVIEW",
    "WS_EVENT",
    "CardError",
    "DecisionCardStore",
    "after_chat_send",
    "answer_gate",
    "answer_text_or_refusal",
    "claimed_answer",
    "decision_turn_tag",
    "enabled",
    "mark_row",
    "open_cards",
    "note_committed",
    "preview_off",
    "publish",
    "ready",
    "schedule_settle",
    "settle_sending",
    "store_for",
    "validate_open",
]
