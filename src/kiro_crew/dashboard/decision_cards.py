"""Decision cards: a Bot's question for the person, kept by the gateway until it is answered.

A Bot that needs the person to choose between a few answers opens a card from its own
DM thread (the machine route in :mod:`kiro_crew.dashboard.handlers.decision_cards`).
The gateway keeps every open card here, so every dashboard tab, and any later surface,
reads one list (``GET /api/decision-cards``) and hears one event
(:data:`WS_EVENT`) when it changes.

A card holds:

* the words the host draws as text: a title, an optional subtitle, and one to
  :data:`MAX_ANSWERS` answers, each a short label, which is also the reply it sends, and,
  optionally, its ``effect`` (what happens if it is picked), a ``hint``, a picture and
  ``final`` (it cannot be taken back, so the card is picked, then sent);
* optionally, a ``body_html`` page the Bot wrote or drew, and its ``look``: the colours the
  host draws the card in. ``GET /api/decision-cards/{id}/frame`` returns the page, the
  look's backdrop and the pictures as checked and redacted at open
  (:mod:`kiro_crew.dashboard.decision_card_page`,
  :mod:`kiro_crew.dashboard.decision_card_look`). The dashboard draws a plain page itself and
  a ``drawn`` one in a locked frame, so nothing in it runs or loads. No button inside it can
  send;
* optionally, a ``chart`` and a ``big`` number: facts the dashboard draws
  (:mod:`kiro_crew.dashboard.decision_card_chart`);
* optionally, ``images``: real pictures, kept as files beside the store and named here
  (:mod:`kiro_crew.dashboard.decision_card_images`).

An open that would be hard to read is refused with what to use instead
(:mod:`kiro_crew.dashboard.decision_card_checks`).

Answering is a send into the card's own thread. The browser posts
``POST /api/chat`` with ``origin: "decision_card"`` and the card and answer ids only;
:func:`answer_text_or_refusal` looks the reply text up on the card, checks the card
belongs to the thread the request names, and runs a Dashboard card's send checks
(:func:`kiro_crew.dashboard.card_send.card_send_refusal`): the owner's dashboard, an
existing crewmate DM thread, the text rules. It skips the "one-click sends" switch (a
Bot's own buttons; these are the host's) and the thread's state: a busy thread steers
or queues it as the owner's composer send, never as an approval's or a question's
answer (:mod:`kiro_crew.dashboard.decision_cards_busy`). The turn is tagged
:data:`DECISION_TURN_PREFIX`, carries the card-origin row mark, and is never an
approval.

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

The store writes ``decision-cards/decision_cards.json`` under the data home, and each
change after that to a log beside it (:mod:`kiro_crew.dashboard.decision_cards_log`), so
unanswered cards survive a restart. At the operator's request that
directory is hidden from sandboxed agent code (``HIDDEN`` in every mode); records are
still not trusted as written: every record and log line carries a keyed MAC under a vault
subkey (the vault is ``HIDDEN`` too), through the same signed-file mechanics the
change-card store uses (:mod:`kiro_crew.dashboard.signed_json_store`): one the gateway did
not write, or that was edited since, is dropped on load, and the rest load.
An open that would make the file larger than :data:`STORE_FILE_MAX`, the most a
restart reads back, is refused, so the gateway can always read its own file.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import (
    decision_card_images,
    decision_cards_kept,
    decision_cards_log,
    signed_json_store,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_ID_META_KEY,
    DECISION_CARD_OPEN_META_KEY,
)
from kiro_crew.dashboard.decision_card_face import answered_face, lacks_page, with_page
from kiro_crew.dashboard.decision_card_open import (  # noqa: F401 - served from here too
    _WIDGET_TAG,
    BODY_MAX_BYTES,
    EFFECT_MAX_CHARS,
    HINT_MAX_CHARS,
    KINDS,
    LABEL_MAX_CHARS,
    MAX_ANSWERS,
    SUBTITLE_MAX_CHARS,
    TITLE_MAX_CHARS,
    CardError,
    validate_open,
)
from kiro_crew.dashboard.decision_cards_delivery import (  # noqa: F401 - served from here too
    _answer_on_disk,
    _landed,
    _row_epoch,
    answer_words,
    answered,
    given_answer,
    newest_user_mid,
)
from kiro_crew.dashboard.decision_cards_gate import (  # noqa: F401 - served from here too
    ANSWER_COMMITTED_KEY,
    ANSWER_FACE_KEY,
    ANSWER_OPEN_KEY,
    ANSWER_ORIGIN,
    ANSWER_REQUEST_KEY,
    ANSWER_TRANSCRIPT_KEY,
    ANSWER_TYPED_KEY,
    ANSWER_UNCONFIRMED_KEY,
    ANSWER_UNWRITTEN_KEY,
    CODE_FINAL_UNCONFIRMED,
    CODE_PREVIEW_OFF,
    DECISION_TURN_PREFIX,
    FINAL_UNCONFIRMED,
    LONG_PARTS,
    PREVIEW,
    TYPED_ANSWER_ID,
    answer_send_refusal,
    card_gate,
    enabled,
    mark_row,
    note_committed,
    on_preview_change,
    preview_off,
    settle_after,
)
from kiro_crew.dashboard.decision_cards_kept import KEPT_KEY
from kiro_crew.dashboard.decision_cards_transcript import transcript_of
from kiro_crew.decision_cards_tag import decision_turn_tag

logger = logging.getLogger(__name__)

# The preview and the answer's request keys live in the light gate module, so the boot
# and an ordinary chat send never load this one (``decision_cards_gate``). Off, the
# default: every route and the answer origin refuse with ``CODE_PREVIEW_OFF``, no settle
# runs, and kept cards are touched only in the cases the RFC's Rollout section lists.


#: The WebSocket event every owner tab gets when the open cards change.
WS_EVENT = "decision_cards_changed"

#: Who opened a card. Only a Bot's own DM chat may open one today; the kind is stored
#: so a card from another kind of chat needs no migration.
OWNER_BOT = "bot"
OWNER_KINDS = frozenset({OWNER_BOT})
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
#: Saved, and shown to its Bot only: the Bot is looking at the picture of it. It opens when
#: the Bot sends it again, or by itself at its ``opens_at`` or at a restart, so a card whose
#: Bot never comes back still reaches the person.
STATUS_DRAFT = "draft"
#: How long a Bot has to look at its card and send it again. A proposal.
DRAFT_SECS = 300.0
#: The most bytes :meth:`DecisionCardStore.mark_dropped` may add to a record on disk. Far
#: above any chat's key; a longer one is not recorded, and a restart leaves that card
#: ``sending``.
_REOPEN_ROOM = 1024
#: More than a card's ``after`` takes on disk (``decision_cards_delivery.newest_user_mid``).
_AFTER_ROOM = 80

#: Row-meta key naming the card a user row answered. Reserved: a caller's own ``meta``
#: cannot write it (see ``RESERVED_ROW_META_KEYS``). A card still ``sending`` after a
#: restart is settled by whether a row in its thread carries its id.
CARD_ID_META_KEY = DECISION_CARD_ID_META_KEY
CARD_OPEN_META_KEY = DECISION_CARD_OPEN_META_KEY

_CARD_ID_RE = re.compile(r"[0-9a-f]{32}")
_MAC_FIELD = signed_json_store.MAC_FIELD
#: A whole-store MAC key used only to measure the file an open would write: every MAC
#: is 64 hex characters whatever the key, so the size is the real file's.
_SIZE_KEY = bytes(32)


def valid_card_id(value: object) -> bool:
    return isinstance(value, str) and bool(_CARD_ID_RE.fullmatch(value))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _read_store(path: Path) -> str:
    return signed_json_store.read_capped(path, STORE_FILE_MAX, "decision cards")


def _write_locked(path: Path, payload: str) -> None:
    """The one write of the store: ``decision_cards.json`` whole, or lines for its log.

    Never leaves a file a restart cannot read. A payload larger than
    :data:`STORE_FILE_MAX` (what :func:`_read_store` accepts) is
    refused before the file is touched, as a failed write: ``flush`` keeps the change
    dirty, and a strict flush raises ``checkpoint_failed`` so its caller rolls back.
    """
    if len(payload.encode("utf-8")) > STORE_FILE_MAX:
        raise OSError("decision cards store would exceed its size limit")
    if path.suffix == decision_cards_log.LOG_SUFFIX:
        decision_cards_log.append_locked(path, payload)
        return
    signed_json_store.write_locked(path, payload)
    with contextlib.suppress(OSError):
        # The old file's changes are in this one; lines left behind name the old file.
        decision_cards_log.log_path(path).unlink(missing_ok=True)


#: Fields the browser's list never carries: the Bot's page and pictures are served by their
#: own route.
_LIST_PRIVATE = frozenset(
    {"session_key", "status", "created", "expires", "transcript", "reopen", "after", KEPT_KEY}
    | set(LONG_PARTS)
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
        #: The cards a send in this process is answering now, by card and open. Not settled
        #: from their thread until that send has its outcome: a refused one's row may still land.
        self.answering: set[tuple[str, Any]] = set()
        #: The dropped answers not known to be out of their chat's file yet, by card and
        #: open (``decision_cards_busy.clear_waiting``). Their cards stay ``sending``.
        self.clearing: dict[tuple[str, Any], Any] = {}
        #: The opens a restart read back. Only these can be an old copy of an answered card,
        #: so only their press looks in the chat for an answer first.
        self.unproven: set[tuple[str, Any]] = set()
        #: What the readers of the owner's event stream were last told is open, and the cards
        #: an answer or their time took away since (``crew_api_decision_card_events``).
        self.told: dict[str, tuple[str, str]] = {}
        self.answered: set[str] = set()
        self.expired: set[str] = set()
        #: The drafts a restart opened, until the next write holds them as open.
        self.undrafted: set[str] = set()
        self._files = decision_cards_log.Files(path)
        self.pictures = decision_card_images.Pictures(path)
        #: Puts a leaving card's waiting answer in its chat's file (``decision_cards_kept``).
        self.hand_over: Callable[[dict[str, Any]], Awaitable[bool]] | None = None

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

        def _read() -> tuple[str | None, bytes, bytes | None, dict[str, int]]:
            try:
                text = _read_store(path)
            except FileNotFoundError:
                text = None
            log = decision_cards_log.of_file(path, text, STORE_FILE_MAX)
            found = self.pictures.found()
            return text, log, None if text is None else self._store_key(), found

        try:
            text, log, key, found = await asyncio.to_thread(_read)
        except Exception:
            logger.warning("decision cards store unavailable; will retry", exc_info=True)
            raise CardError(
                503, "store_unavailable", "the decision cards cannot be read right now"
            ) from None
        if self._loaded:
            return
        if text is not None and key is not None:
            cards = self._files.load(text, log, key, valid_card_id)
            if cards is None:
                # Only a missing file is a new store. A file this gateway cannot parse
                # stays untouched and unloaded, so no open writes over what it holds.
                logger.warning("decision cards store is not a file this gateway wrote")
                raise CardError(
                    503, "store_unavailable", "the decision cards cannot be read right now"
                )
            # A send in flight when the gateway stopped never reported back. It stays
            # ``sending`` until its answer row is found on disk, or opens again when its
            # ``reopen`` says no turn read the answer (:func:`settle_sending`).
            for cid, rec in cards.items():
                # No draft is left, and a gateway with no drafts leaves this on one it opened.
                rec.pop("opens_at", None)
                if rec.get("status") == STATUS_DRAFT:
                    self.undrafted.add(cid)
                if rec.get("status") != STATUS_SENDING:
                    # A draft too: the turn that was looking at it ended with the gateway.
                    rec["status"] = STATUS_OPEN
                entry = (rec.get(KEPT_KEY) or {}).get("entry")
                if (
                    rec["status"] == STATUS_OPEN
                    or rec.get("reopen")
                    or decision_cards_kept.open_of(entry)
                    != (
                        cid,
                        rec.get("open_id"),
                    )
                ):
                    # Of an earlier press: an older gateway opened the card again since.
                    rec.pop(KEPT_KEY, None)
            self._cards = cards
            self.unproven = {(c, rec.get("open_id")) for c, rec in cards.items()}
        self._loaded = True
        self._shown_cards = copy.deepcopy(self._cards)
        # Not a card that was a draft: no reader was told of it (:func:`settle_sending` does).
        self.told = {
            cid: (str(rec.get("open_id") or ""), str(rec.get("session_key") or ""))
            for cid, rec in self._cards.items()
            if rec["status"] == STATUS_OPEN and cid not in self.undrafted
        }
        self.view += 1
        self.pictures.loaded(found)
        await self.pictures.clear(self.every_card)

    def every_card(self) -> list[dict[str, Any]]:
        """The cards in memory and as the file has them: what may still name a picture."""
        return [*self._cards.values(), *self._shown_cards.values()]

    def _serialize(
        self, key: bytes, cards: Iterable[dict[str, Any]] | None = None, file_id: str = "0" * 32
    ) -> str:
        signed = []
        for rec in self._cards.values() if cards is None else cards:
            # ``sending`` is kept: a restart must not offer an answered card again.
            signed.append({**rec, _MAC_FIELD: signed_json_store.record_mac(key, rec)})
        return json.dumps({"version": 1, "id": file_id, "cards": signed}, ensure_ascii=False)

    def _size_with_room(self, cards: Collection[dict[str, Any]]) -> int:
        """The most bytes a file of *cards* takes: as if every open one were already being
        answered and every answer dropped. ``reserve`` and ``mark_dropped`` write more
        later, with no admission check of their own."""
        empty = len(self._serialize(_SIZE_KEY, ()))

        def one(card: dict[str, Any]) -> int:
            size = len(self._serialize(_SIZE_KEY, (card,)).encode("utf-8")) - empty
            grows = len(STATUS_SENDING) - len(card["status"])
            return size + len(", ") + _REOPEN_ROOM + _AFTER_ROOM + grows

        return empty - len(", ") + self._files.size(cards, one)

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
        # A card the file holds is read from its copy until this is written, and that write
        # moves the version: a read never pairs a newer version with what it showed before.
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

    async def flush(self, *, strict: bool = False, fold: bool = False) -> bool:
        """Write the current state if it changed. True once it is on disk.

        A failed write is logged and the state stays dirty, so the next flush writes it.
        With *strict* it raises ``CardError`` 503: the caller is about to tell someone
        the change was made and must not. *fold*: write even with no change, to end the log.
        """
        target = self._seq
        if self._path is None or (self.in_file(target) and not fold):
            return True
        async with self._write_lock:
            # A write that ran while this one waited may already hold every change.
            if self.in_file(target) and not fold:
                return True
            try:
                if fold and not self._loaded:
                    raise RuntimeError("the cards were not read: their file stays as it is")
                key = await asyncio.to_thread(self._store_key)
                # Read with the state it names, after the await: a change made while the
                # key was read is in this payload, so its own flush finds it written.
                seq = self._seq
                write = self._files.plan(
                    key, self._cards, self._shown_cards, list(self._changed), self._serialize
                )
                try:
                    if write.text:
                        await asyncio.to_thread(_write_locked, write.path, write.text)
                except BaseException:
                    self._files.lost()
                    raise
            except Exception:
                logger.warning("could not persist decision cards", exc_info=True)
                if strict:
                    raise CardError(
                        503, "checkpoint_failed", "the decision card could not be saved"
                    ) from None
                return False
            self._written_seq = max(self._written_seq, seq)
            self._files.wrote(write, self._shown_cards)
            self.view += 1
            self._changed = {c: n for c, n in self._changed.items() if not self.in_file(n)}
        # A card that is gone from the file takes its pictures along.
        await self.pictures.clear(self.every_card)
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
        """Drop expired cards, ``sending`` ones included, and open each draft whose time is
        up. True when one was dropped.

        A ``sending`` card whose thread never shows its answer leaves at the same
        time an unanswered one does. One that keeps its waiting answer stays until the
        chat's file has it (``decision_cards_kept.settle_places``).
        """
        now = self._clock()
        gone = [
            cid
            for cid, rec in self._cards.items()
            if rec["expires"] <= now and not rec.get(KEPT_KEY)
        ]
        for cid in gone:
            del self._cards[cid]
            self._change(cid)
        self.expired.update(gone)
        for cid in self.undrafted & self._cards.keys():
            self._change(cid)
        self.undrafted.clear()
        for cid, rec in self._cards.items():
            if rec["status"] == STATUS_DRAFT and rec["opens_at"] <= now:
                rec["status"] = STATUS_OPEN
                del rec["opens_at"]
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
        after: str = "",
        opens_in: float = 0.0,
    ) -> tuple[dict[str, Any], bool]:
        """Add a card for the chat *slot_key*: ``(record, created)``. Raises ``CardError``.

        *owner_kind* is one of :data:`OWNER_KINDS`, *owner_name* the Bot's member name.
        *after*: as :meth:`reserve` takes it. With *pending* a new card stays out of every read until its write lands (:meth:`open_saved`).
        With *opens_in* it is a draft, which opens by itself after that many seconds.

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
        if after:
            rec["after"] = after
        if opens_in:
            rec["status"] = STATUS_DRAFT
            rec["opens_at"] = now + opens_in
        self._cards[rec["card_id"]] = rec
        # The file this open would write must fit what a restart reads back
        # (STORE_FILE_MAX), or the gateway would refuse its own checkpoint.
        try:
            size = self._size_with_room(self._cards.values())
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
        # Measured as the whole file is, so chats within their share cannot fill it, and in
        # UTF-8, not escaped, so one that writes Chinese gets the same quarter.
        if len(own) > 1 and self._size_with_room(own) > BOT_SHARE_MAX:
            del self._cards[rec["card_id"]]
            raise CardError(
                409,
                "decision_card_bot_limit",
                "this chat's open decision cards use its share of the store; "
                "withdraw one of them or shrink body_html before opening another",
            )
        named = set().union(*map(decision_card_images.files_of, own))
        if len(own) > 1 and self.pictures.size(named) > decision_card_images.CHAT_MAX_BYTES:
            del self._cards[rec["card_id"]]
            raise CardError(
                409,
                "decision_card_bot_limit",
                "the pictures of this chat's open decision cards take too much room; "
                "withdraw one of them or send smaller pictures",
            )
        if pending:
            self._pending.add(rec["card_id"])
        self._change(rec["card_id"])
        return rec, True

    async def open_saved(self, *, replaces: str = "", **fields: Any) -> tuple[dict[str, Any], bool]:
        """:meth:`open_card`, on disk before it returns (``checkpoint_failed`` if not).

        Held under :attr:`open_lock`, and no read shows the card until its write lands.
        *replaces* names the chat's own card this one takes the place of, under its id: a
        draft, or one that opened by itself and is not answered. A refused or failed open
        leaves that card as it was.
        """
        async with self.changing():
            old = self.get(replaces) if replaces else None
            if replaces and (
                old is None
                or old["status"] == STATUS_SENDING
                or old["slot"] != fields["slot_key"]
                or not _same_transcript(old, fields.get("transcript", ""))
            ):
                raise CardError(
                    409,
                    "decision_card_draft_gone",
                    "that card no longer waits: it opened by itself and was answered, or it "
                    "was withdrawn",
                )
            if replaces:
                fields["card_id"] = replaces
            card_id = str(fields.get("card_id") or "")
            before = (self._cards.get(card_id), self._changed.get(card_id, 0))
            if old is not None:
                del self._cards[card_id]
            try:
                rec, created = self.open_card(pending=True, **fields)
            except CardError:
                if old is not None:
                    self._cards[card_id] = old
                raise
            cid = rec["card_id"]
            await self._save(cid, (lambda: self._put_back(cid, *before)) if created else None)
            self._pending.discard(cid)
            self.view += 1
            return rec, created

    def draft_titled(self, slot_key: str, transcript: str, title: str) -> str:
        """The id of *slot_key*'s draft that asks *title*, or ``""``: a Bot that sends its
        card again without naming the draft means that one."""
        return next(
            (
                cid
                for cid, rec in self._cards.items()
                if rec["status"] == STATUS_DRAFT
                and rec["slot"] == slot_key
                and rec["title"] == title
                and _same_transcript(rec, transcript)
            ),
            "",
        )

    def _visible(self, card_id: str) -> dict[str, Any] | None:
        return None if card_id in self._pending else self._cards.get(card_id)

    def withdraw(self, card_id: str, slot_key: str, transcript: str = "") -> dict[str, Any] | None:
        """Remove *slot_key*'s own card *card_id*, open or ``sending``; return it, or ``None``.

        A card a restart left ``sending`` with no ``reopen`` is not opened again, since a
        Shared Crew restart note can still write its answer row (``host_hooks._deliver``);
        its Bot sees it in its list and takes it back here.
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
            live = self._visible(card_id)
            if live is not None and live.get(KEPT_KEY) and live["slot"] == slot_key:
                # The answer still goes to the Bot: the chat's file has it before the card goes.
                if self.hand_over is not None and not await self.hand_over(live):
                    raise CardError(
                        503, "checkpoint_failed", "the card's waiting answer could not be saved"
                    )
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

    def reserve(self, card_id: str, after: str = "") -> None:
        """Mark *card_id* as being answered. *after* is the ``mid`` of a row already in its
        thread: the answer comes later, so a look for it stops there (:func:`_landed`)."""
        self._cards[card_id]["status"] = STATUS_SENDING
        if after:
            self._cards[card_id]["after"] = after
        self._change(card_id)

    async def reserve_saved(
        self, card_id: str, expected: dict[str, Any] | None = None, after: str = ""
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
            self.reserve(card_id, after)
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
        rec.pop("reopen", None)
        rec.pop(KEPT_KEY, None)
        if renew:
            rec["open_id"] = uuid.uuid4().hex
        self._change(card_id)
        return True

    def mark_dropped(self, card_id: str, open_id: object, history_key: str) -> None:
        """Record that no turn read the answer to this open: it is to open again.

        *history_key* is the chat's file the answer has to be out of first; ``""`` takes
        the record back. On the card itself (``reopen``), so a restart before the card is
        open goes on from here: without it nothing tells such an answer from one a turn
        may have read.
        """
        rec = self._cards.get(card_id)
        if rec is None or rec["status"] != STATUS_SENDING or not _same_open(rec, open_id):
            return
        if history_key and rec.pop(KEPT_KEY, None):
            # In the same write as ``reopen``: a restart opens the card and gives nothing back.
            self._change(card_id)
        field = json.dumps({"reopen": history_key}, ensure_ascii=False)
        if len(field.encode("utf-8", "surrogatepass")) > _REOPEN_ROOM:
            return  # no room was kept for it: the write could outgrow STORE_FILE_MAX
        if rec.pop("reopen", "") != history_key:
            self._change(card_id)
        if history_key:
            rec["reopen"] = history_key

    def keeps(self, card_id: str, open_id: object) -> bool:
        """Whether this open's record holds its waiting answer."""
        rec = self._cards.get(card_id)
        return rec is not None and _same_open(rec, open_id) and bool(rec.get(KEPT_KEY))

    def drop_kept(self, card_id: str, open_id: object) -> None:
        """Take this open's waiting answer off its record; the card stays ``sending``."""
        if self.keeps(card_id, open_id):
            del self._cards[card_id][KEPT_KEY]
            self._change(card_id)

    def finish(self, card_id: str, open_id: object = ANY_OPEN, *, answered: bool = True) -> bool:
        """The answer's row is on disk in its thread: remove the card. True when it was there.

        *open_id* is the open that row answers: a card the Bot opened again under its
        id since then is a new one and stays. Not *answered*: it goes with its deleted chat.
        """
        rec = self._cards.get(card_id)
        if rec is None or not _same_open(rec, open_id):
            return False
        del self._cards[card_id]
        self._change(card_id)
        if answered:
            self.answered.add(card_id)
        return True

    def is_sending(self, card_id: str) -> bool:
        rec = self._cards.get(card_id)
        return rec is not None and rec["status"] == STATUS_SENDING

    def may_settle(self, rec: dict[str, Any]) -> bool:
        """Whether *rec*'s answer row, once on disk, may finish it now."""
        one = (rec["card_id"], rec.get("open_id"))
        return one not in self.answering and one not in self.clearing

    def undecided(self, card_id: str, open_id: object) -> bool:
        """Whether the answer this open got, if any, may not be the chat's: its send still
        runs, or it was dropped and the card waits to open again."""
        rec = self._cards.get(card_id)
        if rec is not None and _same_open(rec, open_id) and rec.get("reopen"):
            return True
        return (card_id, open_id) in self.answering or (card_id, open_id) in self.clearing

    def ran_out(self, card_id: str) -> bool:
        """Whether *card_id* is held as open and its time is up: the next sweep drops it."""
        rec = self._cards.get(card_id)
        return rec is not None and rec["status"] == STATUS_OPEN and rec["expires"] <= self._clock()

    def sending(self) -> list[dict[str, Any]]:
        """The cards whose answer may be in their thread and is not known to be on disk."""
        return [rec for rec in self._cards.values() if rec["status"] == STATUS_SENDING]

    # ── reads ──

    def public(self, rec: dict[str, Any]) -> dict[str, Any]:
        out = {k: copy.deepcopy(v) for k, v in rec.items() if k not in _LIST_PRIVATE}
        out["has_body"] = bool(rec.get("body_html"))
        media = rec.get("media") or {}
        if media.get("art"):
            out["has_art"] = True
        for answer in out["answers"]:
            answer["send"] = answer["label"]  # a card stored with other words sends these too
            if answer["id"] in (media.get("pictures") or {}):
                answer["has_picture"] = True
        out.pop("later_send", None)  # a card stored while cards had a Later button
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
                **(
                    {"opens_in_secs": max(0, int(rec["opens_at"] - now))}
                    if rec["status"] == STATUS_DRAFT
                    else {}
                ),
            }
            for rec in self._readable()
            if rec["slot"] == slot_key
            and rec["expires"] > now
            and _same_transcript(rec, transcript)
        ]

    def open_records(self) -> list[dict[str, Any]]:
        """The record of every open card, oldest first, for a reader that changes none.

        A read: an expired card is left out, and :func:`publish` drops it.
        """
        now = self._clock()
        return [
            rec for rec in self._readable() if rec["status"] == STATUS_OPEN and rec["expires"] > now
        ]

    def list_open(self, slots: Callable[[str], bool] | None = None) -> list[dict[str, Any]]:
        """Every open card as the tray reads it; *slots* filters on the thread's slot key."""
        return [
            self.public(rec) for rec in self.open_records() if slots is None or slots(rec["slot"])
        ]

    def next_expiry(self) -> float | None:
        """When the sweep next has work: a card it may drop expires, or a draft opens by itself."""
        return min(
            (
                rec.get("opens_at", rec["expires"])
                for rec in self._cards.values()
                if not rec.get(KEPT_KEY)
            ),
            default=None,
        )


def store_path() -> Path:
    from kiro_crew.config.loader import config_dir

    return Path(config_dir()) / STORE_DIR_LEAF / STORE_FILENAME


def store_for(state: Any) -> DecisionCardStore:
    """The one store attached to this gateway's dashboard state."""
    store = getattr(state, "_decision_card_store", None)
    if not isinstance(store, DecisionCardStore):
        path = store_path()
        store = DecisionCardStore(path, vault_dir=path.parent.parent)
        store.hand_over = lambda rec: decision_cards_kept.hand_over(state, rec)
        state._decision_card_store = store
        decision_cards_log.fold_at_exit(store)
    return store


def page_back(store: DecisionCardStore, meta: Any) -> Any:
    """*meta* with its card's page from the record of the open it answers, when it lacks it."""
    if not lacks_page(meta):
        return meta
    rec = store.get(meta.get(CARD_ID_META_KEY)) or {}
    return with_page(meta, rec if rec.get("open_id") == meta.get(CARD_OPEN_META_KEY) else {})


async def settle_sending(state: Any) -> bool:
    """Finish every ``sending`` card whose answer row is on disk. True while any is left.

    Evidence only: a card whose row is not found stays ``sending`` (not listed, not
    answerable) until it shows up or the card expires. The one card opened again from
    here had its answer dropped unread, in this run or (its record says so) an earlier
    one, and opens once that answer is out of its chat's file
    (``decision_cards_busy.clear_waiting``).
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
    if store.clearing or any(rec.get("reopen") for rec in store.sending()):
        from kiro_crew.dashboard.decision_cards_busy import clear_waiting

        await clear_waiting(state, store)
    await decision_cards_kept.settle_places(state, store)
    await decision_cards_kept.give_back(state, store)

    def settles(rec: dict[str, Any]) -> bool:
        # Not one that waits again after its turn, before its chat's file has it.
        waits = rec.get(KEPT_KEY) and decision_cards_kept.waits_in_chat(state, rec)
        return store.may_settle(rec) and not waits

    landed = [rec for rec in store.sending() if settles(rec) and await _landed(state, rec)]
    due = store.next_expiry()
    # ``held_back``: a change made while the preview was off (a refused answer's
    # release) or whose retry timer fired then is written and told now.
    # ``undrafted``: the draft a restart opened is written as open and told once.
    expired = due is not None and due <= store._clock()
    if landed or store.held_back() or store.undrafted or expired:
        await publish(
            state,
            lambda: [
                store.finish(rec["card_id"], rec.get("open_id"))
                for rec in landed
                if store.is_sending(rec["card_id"]) and settles(rec)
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
    publish once it is on again. One that takes a waiting answer off its card is written
    all the same: the answer left the chat, and no later start may give it back.
    """
    on = await asyncio.to_thread(enabled)
    store = store_for(state)
    if on:
        await decision_cards_kept.settle_places(state, store)
    # *change* and the write that carries it hold the store's lock (:meth:`changing`).
    async with store.changing():
        if change is not None:
            change()
        if not on and not decision_cards_kept.owes_the_file(store):
            return
        # Expired cards are dropped here, on the write path, never on a read.
        store._sweep()
        flushed = await store.flush()
    if not flushed:
        _retry_flush(state)
    if not on:
        return
    _arm_expiry(state)
    if not flushed and store.held_back():
        return
    try:
        state.broadcast_ws_owners(WS_EVENT, listing(state))
    except Exception:
        logger.debug("decision cards broadcast failed", exc_info=True)
    from kiro_crew.dashboard import crew_api_decision_card_events

    crew_api_decision_card_events.changed(state, store)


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
    card_send._audit(request, slot, refusal, source=ANSWER_ORIGIN)
    return refusal


def is_final(rec: dict[str, Any], answer_id: Any) -> bool:
    """Whether *answer_id* is an answer of *rec* that cannot be taken back."""
    return any(a["id"] == answer_id and a.get("final") is True for a in rec["answers"])


async def gone_with_its_chat(state: Any, rec: dict[str, Any]) -> bool | None:
    """Whether the chat that asked *rec* was deleted: the card then goes with it, whether or
    not another chat took its name. ``None`` when the chat's file cannot be read."""
    if not rec.get("transcript"):
        return False
    # Read under the key the card was opened with, so the two reads name one file.
    now = await transcript_of(state, str(rec.get("session_key") or ""))
    if now is None or now == rec["transcript"]:
        return None if now is None else False
    store = store_for(state)
    await publish(state, lambda: store.finish(rec["card_id"], rec.get("open_id"), answered=False))
    return True


async def answer_text_or_refusal(
    request: web.Request, state: Any, slot: Any, claimed: tuple[Any, Any, Any], typed: Any = ""
) -> str | web.Response:
    """The reply text for *claimed*, with the card reserved, or the refusal to return.

    *typed*: the send's ``message``: the words the owner typed when *claimed* names
    ``TYPED_ANSWER_ID`` (:func:`answer_words`).

    *slot* is the thread the request names, looked up without creating it.
    """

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
    if rec is None or (rec.get("open_id") and seen_open != rec["open_id"]):
        # Taken or gone, or the Bot opened another card under this id since the list was
        # read. The open the person saw may have got its answer before that.
        named = valid_card_id(card_id) and isinstance(seen_open, str)
        held = store.get(card_id)
        undecided = named and store.undecided(card_id, seen_open)
        given = None
        if named and not undecided:
            settled = held is None or held.get("open_id") != seen_open
            given = given_answer(slot, card_id, seen_open, settled=settled)
        if given is not None:
            return answered(request, slot, claimed, given, typed)
        # An old record has no ``open_id``: any answer to it is to the open being answered.
        if undecided or (
            rec is None and held is not None and held.get("open_id") in (None, "", seen_open)
        ):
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
    deleted = await gone_with_its_chat(state, rec)
    if deleted is None:
        return _refuse(
            request, slot, 503, "checkpoint_failed", "the decision card's thread could not be read"
        )
    if deleted:
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    text = answer_words(rec, answer_id, typed)
    if not text:
        return _refuse(request, slot, 400, "decision_answer_invalid", "no such answer on this card")
    # A card already answered in its thread (an old copy of the store brought it back
    # open) settles here instead of sending its answer a second time.
    old = (rec["card_id"], rec.get("open_id")) in store.unproven
    landed = await _landed(state, rec) if old else False
    if landed is None:
        return _refuse(
            request, slot, 503, "checkpoint_failed", "the decision card's thread could not be read"
        )
    if landed:
        await publish(state, lambda: store.finish(rec["card_id"], rec.get("open_id")))
        given = given_answer(slot, card_id, seen_open) or {}
        return answered(request, slot, claimed, given, typed)
    if request.get(ANSWER_UNCONFIRMED_KEY) and is_final(rec, answer_id):
        # Judged here, on the open that is then reserved: whatever the caller saw before may
        # have changed while this waited.
        return _refuse(request, slot, 400, CODE_FINAL_UNCONFIRMED, FINAL_UNCONFIRMED)
    by_hand = answer_id == TYPED_ANSWER_ID
    refusal = await answer_send_refusal(request, state, slot, text, typed=by_hand)
    if refusal is not None:
        return refusal
    # On disk as ``sending`` before the send runs: a restart mid-send then settles the
    # card from its thread (:func:`ready`) instead of offering it again. Checked again
    # under the lock: a second tab may have reserved it during the awaits above.
    try:
        # The card read above, not one the Bot opened again under its id meanwhile.
        reserved = await store.reserve_saved(rec["card_id"], rec, newest_user_mid(slot))
    except CardError as exc:
        # A tab that listed the cards meanwhile saw it taken: tell it the card is open.
        await publish(state)
        return _refuse(request, slot, exc.status, exc.code, exc.message)
    if reserved is None:
        return _refuse(request, slot, 404, "decision_card_not_found", "this card is no longer open")
    if not reserved:
        return _refuse(request, slot, 409, "decision_card_answering", "this card is being answered")
    # Until :func:`after_chat_send` has this send's outcome.
    store.answering.add((rec["card_id"], rec.get("open_id")))
    request[ANSWER_REQUEST_KEY] = rec["card_id"]
    request[ANSWER_OPEN_KEY] = rec.get("open_id")
    request[ANSWER_TYPED_KEY] = by_hand
    face = request[ANSWER_FACE_KEY] = answered_face(rec, answer_id, text)
    # Before the answer's row is written: the card, and its pictures here, go once it is.
    await decision_card_images.keep_in_chat(state, slot, store.pictures.folder, face)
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
    answer = await answer_text_or_refusal(request, state, slot, claimed, body.get("message"))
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
    from kiro_crew.dashboard.decision_cards_busy import drop_saved, open_refused

    try:
        if not request.get(ANSWER_COMMITTED_KEY):
            # Written open again, so a refused send leaves no durable ``sending``.
            await open_refused(request, state, store)
        else:
            drop_saved(request, state)
            # Not listed while ``sending``: tell the tabs, then wait for the row.
            schedule_settle(state)
            await publish(state)
    finally:
        store.answering.discard((card_id, request.get(ANSWER_OPEN_KEY)))


__all__ = [
    "ANSWER_ORIGIN",
    "CARD_ID_META_KEY",
    "CARD_TTL_SECS",
    "CODE_PREVIEW_OFF",
    "DECISION_TURN_PREFIX",
    "KINDS",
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
