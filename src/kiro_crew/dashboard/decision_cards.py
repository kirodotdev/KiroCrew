"""Decision cards: a Bot's question for the person, kept by the gateway until it is answered.

A Bot that needs the person to choose between a few answers opens a card from its own
DM thread (the machine route in :mod:`kiro_crew.dashboard.handlers.decision_cards`).
The gateway keeps every open card here, so every dashboard tab, and any later surface,
reads one list (``GET /api/decision-cards``) and hears one event
(:data:`WS_EVENT`) when it changes.

A card holds:

* the words the host draws as text: a title, an optional subtitle, and one to
  :data:`MAX_ANSWERS` answers, each a short label and the reply it sends;
* optionally, a ``body_html`` page the Bot drew (evidence, thumbnails). The host
  shows it only inside the same sandboxed, network-closed frame a Dashboard page
  gets (``GET /api/decision-cards/{id}/frame`` returns its body half,
  :func:`kiro_crew.dashboard_frame.compose_body`). No button inside it can send.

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
import copy
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import signed_json_store
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY
from kiro_crew.dashboard.decision_cards_gate import (  # noqa: F401 - served from here too
    ANSWER_COMMITTED_KEY,
    ANSWER_ORIGIN,
    ANSWER_REQUEST_KEY,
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
LABEL_MAX_CHARS = 24
#: The Bot's own page inside the card, inline images included.
BODY_MAX_BYTES = 128 * 1024
#: An unanswered card leaves the list after this long.
CARD_TTL_SECS = 7 * 24 * 3600
#: The store's own directory under the data home, hidden from sandboxed code
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``); a directory because the write renames a
#: temp sibling into place.
STORE_DIR_LEAF = "decision-cards"
STORE_FILENAME = "decision_cards.json"
STORE_FILE_MAX = 24 * 1024 * 1024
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


def _clean(value: Any, field: str, limit: int, *, required: bool, newlines: bool = False) -> str:
    """*value* as a trimmed, redacted string within *limit* characters, or a ``CardError``."""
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
    if len(text) > limit:
        raise CardError(
            400, "invalid_card", f"{field} is {len(text)} characters; the limit is {limit}"
        )
    if _has_control(text) or (not newlines and "\n" in text):
        raise CardError(400, "invalid_card", f"{field} has control characters")
    return text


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
        answers.append(
            {
                "id": answer_id,
                "label": _clean(
                    raw.get("label"), f"answers[{i}].label", LABEL_MAX_CHARS, required=True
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
                f"body_html is over {BODY_MAX_BYTES} bytes; shrink inline images",
            )
        try:
            dashboard_frame.validate_page(body_html)
        except dashboard_frame.PageError as exc:
            raise CardError(400, "invalid_card", f"body_html: {exc}") from None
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
_LIST_PRIVATE = frozenset({"session_key", "body_html", "status", "created", "expires"})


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
        self._written_seq = 0
        self._write_lock = asyncio.Lock()
        #: Held across an open and the write that makes it durable, so a concurrent retry
        #: of the same open never acknowledges a card the first one then takes back.
        self.open_lock = asyncio.Lock()
        #: Opens not yet on disk: no read returns them, so an open whose write then fails
        #: was never shown to anyone (:meth:`open_saved`).
        self._pending: set[str] = set()
        #: Each card's latest change no successful write has carried yet: its number in
        #: ``_seq``. A card listed here is shown as nothing until :meth:`in_file` says the
        #: file holds it (a reopening whose write failed stays out of every list).
        self._changed: dict[str, int] = {}
        #: The cards the file holds, as last written or read. A card it never held is
        #: not hidden by :meth:`_shown`; an open stays out of reads by ``_pending``.
        self._file_ids: set[str] = set()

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
            self._file_ids.add(rec["card_id"])
        if dropped:
            logger.warning("decision cards store: dropped %d record(s) it did not write", dropped)

    def _serialize(self, key: bytes) -> str:
        signed = []
        for rec in self._cards.values():
            # ``sending`` is kept: a restart must not offer an answered card again.
            signed.append({**rec, _MAC_FIELD: signed_json_store.record_mac(key, rec)})
        return json.dumps({"version": 1, "cards": signed}, ensure_ascii=False)

    def _dirty(self, card_id: str) -> None:
        self._seq += 1
        self._changed[card_id] = self._seq

    def in_file(self, seq: int) -> bool:
        """Whether the change numbered *seq* is in the file: a successful write carried it.

        The one answer to that question. A caller whose write failed asks it before it
        rolls memory back (:meth:`_save`), and a read or a publish shows a card only once
        its latest change is in the file (:meth:`_shown`, :meth:`held_back`).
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
                ids = set(self._cards)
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
            self._file_ids = ids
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

    def _put_back(self, card_id: str, rec: dict[str, Any] | None, mark: int) -> None:
        """Undo a change no write carried: the card as it was, and its change number."""
        self._pending.discard(card_id)
        if rec is None:
            self._cards.pop(card_id, None)
        else:
            self._cards[card_id] = rec
        if mark:
            self._changed[card_id] = mark
        else:
            self._changed.pop(card_id, None)

    def held_back(self) -> bool:
        """Whether memory holds a change the file does not."""
        return any(not self.in_file(n) for n in self._changed.values())

    def _shown(self, rec: dict[str, Any]) -> bool:
        """Whether a read may show *rec*: its latest change is in the file, or the file
        never held it."""
        cid = rec["card_id"]
        return cid not in self._file_ids or self.in_file(self._changed.get(cid, 0))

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
            self._dirty(cid)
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
        }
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
        if pending:
            self._pending.add(rec["card_id"])
        self._dirty(rec["card_id"])
        return rec, True

    async def open_saved(self, **fields: Any) -> tuple[dict[str, Any], bool]:
        """:meth:`open_card`, on disk before it returns (``checkpoint_failed`` if not).

        Held under :attr:`open_lock`, and no read shows the card until its write lands.
        """
        async with self.open_lock:
            card_id = str(fields.get("card_id") or "")
            before = (self._cards.get(card_id), self._changed.get(card_id, 0))
            rec, created = self.open_card(pending=True, **fields)
            cid = rec["card_id"]
            await self._save(cid, (lambda: self._put_back(cid, *before)) if created else None)
            self._pending.discard(cid)
            return rec, created

    def _visible(self, card_id: str) -> dict[str, Any] | None:
        return None if card_id in self._pending else self._cards.get(card_id)

    def withdraw(self, card_id: str, slot_key: str) -> dict[str, Any] | None:
        """Remove *slot_key*'s own card *card_id*, open or ``sending``; return it, or ``None``.

        A card a restart left ``sending`` is not reopened, since a Shared Crew restart
        note can still write its answer row (``host_hooks._deliver``); its Bot sees it
        in its list and takes it back here.
        """
        rec = self._visible(card_id)
        if rec is None or rec["slot"] != slot_key:
            return None
        del self._cards[card_id]
        self._dirty(card_id)
        return rec

    async def withdraw_saved(self, card_id: str, slot_key: str) -> dict[str, Any] | None:
        """:meth:`withdraw`, on disk before it returns; a failed write puts the card back.

        Held under :attr:`open_lock`, so no open takes the room it left until it settled.
        """
        async with self.open_lock:
            mark = self._changed.get(card_id, 0)
            rec = self.withdraw(card_id, slot_key)
            if rec is not None:
                await self._save(card_id, lambda: self._put_back(card_id, rec, mark))
            return rec

    def get_open(self, card_id: object) -> dict[str, Any] | None:
        """The open card *card_id*, or ``None`` (unknown, expired, or a send in flight)."""
        self._sweep()
        if not valid_card_id(card_id):
            return None
        rec = self._visible(str(card_id))
        return rec if rec is not None and rec["status"] == STATUS_OPEN else None

    def get(self, card_id: object) -> dict[str, Any] | None:
        """The card *card_id* in any status, unless it has expired. Changes nothing."""
        if not (isinstance(card_id, str) and valid_card_id(card_id)):
            return None
        rec = self._visible(card_id)
        return rec if rec is not None and rec["expires"] > self._clock() else None

    def reserve(self, card_id: str) -> None:
        self._cards[card_id]["status"] = STATUS_SENDING
        self._dirty(card_id)

    async def reserve_saved(self, card_id: str) -> bool:
        """:meth:`reserve`, on disk before it returns; a failed write leaves it open.

        False when the card is not open once :attr:`open_lock` is held. Held as a
        withdrawal is, so neither can undo over the other's failed write.
        """
        async with self.open_lock:
            if self.get_open(card_id) is None:
                return False
            before = (dict(self._cards[card_id]), self._changed.get(card_id, 0))
            self.reserve(card_id)
            await self._save(card_id, lambda: self._put_back(card_id, *before))
            return True

    def release(self, card_id: str) -> bool:
        """Chat admission refused the answer before its row was written: open again.

        True when it changed. The only way out of ``sending`` other than
        :meth:`finish`.
        """
        rec = self._cards.get(card_id)
        if rec is None or rec["status"] != STATUS_SENDING:
            return False
        rec["status"] = STATUS_OPEN
        self._dirty(card_id)
        return True

    def finish(self, card_id: str) -> bool:
        """The answer's row is on disk in its thread: remove the card. True when it was there."""
        if self._cards.pop(card_id, None) is None:
            return False
        self._dirty(card_id)
        return True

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

    def list_for_bot(self, slot_key: str) -> list[dict[str, Any]]:
        """*slot_key*'s own cards, open or being answered, oldest first, for its Bot."""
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
            for rec in self._cards.values()
            if rec["slot"] == slot_key
            and rec["card_id"] not in self._pending
            and rec["expires"] > now
            and self._shown(rec)
        ]

    def list_open(self, slots: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Every open card, oldest first; *slots* filters on the thread's slot key.

        A read: an expired card is left out, and :func:`publish` drops it.
        """
        now = self._clock()
        return [
            self.public(rec)
            for rec in self._cards.values()
            if rec["status"] == STATUS_OPEN
            and rec["card_id"] not in self._pending
            and rec["expires"] > now
            and self._shown(rec)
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


def _answer_on_disk(log: Any, history_key: str, card_id: str, since: float) -> bool:
    """Whether the transcript *history_key* on disk holds the user row answering *card_id*.

    Blocking: run off the loop. Reads newest first and stops at the first row older
    than *since* (the card's creation), so an old thread is not read whole.
    """

    def consume(rows: Any) -> bool:
        for row in rows:
            if not isinstance(row, dict):
                continue
            meta = row.get("meta")
            if (
                row.get("role") == "user"
                and isinstance(meta, dict)
                and meta.get(CARD_ID_META_KEY) == card_id
            ):
                return True
            if _row_epoch(row) < since:
                return False
        return False

    return bool(log.read_newest_first(history_key, consume, chained=True))


async def _landed(state: Any, rec: dict[str, Any]) -> bool:
    """Whether *rec*'s answer row is durable in its thread's transcript.

    False when it is not there yet AND when it cannot be told (no transcript store,
    an unreadable file): either way the card stays ``sending`` and is read again.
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
            _answer_on_disk, log, key, rec["card_id"], float(rec["created"]) - 1.0
        )
    except Exception:
        logger.warning("decision card %s: thread unreadable", rec["card_id"], exc_info=True)
        return False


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
    changed = store._sweep()
    for rec in store.sending():
        if await _landed(state, rec):
            changed = store.finish(rec["card_id"]) or changed
    if changed:
        await publish(state)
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


def open_cards(state: Any) -> list[dict[str, Any]]:
    """Every open card, whether or not its Bot's tab is open in this gateway right now.

    A restart restores a Bot's tab only once someone opens it, and the card must show
    before that. The answer opens the tab first (``POST /api/members/{slug}/thread``).
    """
    return store_for(state).list_open()


#: How long a failed write waits before it is tried again.
_FLUSH_RETRY_SECS = 5.0


async def publish(state: Any) -> None:
    """Persist the store, then tell every owner tab the open cards.

    A change that could not be saved is tried again shortly, so an answered or
    withdrawn card does not come back after a restart, and the tabs are not told of it
    until it is written: the retry publishes it once its write lands. A failure whose
    rollback left memory as the file holds it is told at once. A timer that fires after
    the preview was turned off writes nothing; the change is written on the next
    publish once it is on again.
    """
    if not await asyncio.to_thread(enabled):
        return
    store = store_for(state)
    # Expired cards are dropped here, on the write path, never on a read.
    store._sweep()
    flushed = await store.flush()
    if not flushed:
        _retry_flush(state)
    _arm_expiry(state)
    if not flushed and store.held_back():
        return
    try:
        state.broadcast_ws_owners(WS_EVENT, {"cards": open_cards(state)})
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


def claimed_answer(body: dict) -> tuple[Any, Any] | None:
    """``(card_id, answer_id)`` when a ``POST /api/chat`` body answers a card, else ``None``."""
    if body.get("origin") != ANSWER_ORIGIN:
        return None
    decision = body.get("decision")
    if not isinstance(decision, dict):
        return ("", "")
    return (decision.get("card_id"), decision.get("answer_id"))


def _refuse(request: web.Request, slot: Any, status: int, code: str, error: str) -> web.Response:
    from kiro_crew.dashboard import card_send

    refusal = web.json_response({"error": error, "code": code}, status=status)
    card_send._audit(request, slot, refusal)
    return refusal


async def answer_text_or_refusal(
    request: web.Request, state: Any, slot: Any, claimed: tuple[Any, Any]
) -> str | web.Response:
    """The reply text for *claimed*, with the card reserved, or the refusal to return.

    *slot* is the thread the request names, looked up without creating it.
    """
    from kiro_crew.dashboard import card_send

    card_id, answer_id = claimed
    try:
        store = await ready(state)
    except CardError as exc:
        return exc.response()
    rec = store.get_open(card_id)
    if rec is None:
        if valid_card_id(card_id) and store.get(card_id) is not None:
            return _refuse(
                request, slot, 409, "decision_card_answering", "this card is being answered"
            )
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    if slot is None or slot.key != rec["slot"]:
        return _refuse(
            request,
            slot,
            403,
            "card_target_invalid",
            "a decision card can only answer into the chat that opened it",
        )
    if answer_id == LATER_ANSWER_ID and rec.get("later_send"):
        text = rec["later_send"]
    else:
        text = next((a["send"] for a in rec["answers"] if a["id"] == answer_id), "")
    if not text:
        return _refuse(request, slot, 400, "decision_answer_invalid", "no such answer on this card")
    # A card already answered in its thread (an old copy of the store brought it back
    # open) settles here instead of sending its answer a second time.
    if await _landed(state, rec):
        store.finish(rec["card_id"])
        await publish(state)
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
        reserved = await store.reserve_saved(rec["card_id"])
    except CardError as exc:
        # A tab that listed the cards meanwhile saw it taken: tell it the card is open.
        await publish(state)
        return _refuse(request, slot, exc.status, exc.code, exc.message)
    if not reserved:
        return _refuse(request, slot, 409, "decision_card_answering", "this card is being answered")
    request[ANSWER_REQUEST_KEY] = rec["card_id"]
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
    if not request.get(ANSWER_COMMITTED_KEY):
        # Written open again, so a refused send leaves no durable ``sending``.
        changed = store.release(card_id)
    else:
        # Not listed while ``sending``: tell the tabs, then wait for the row.
        changed = True
        schedule_settle(state)
    if changed:
        await publish(state)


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
