"""Gateway-owned waiting-on-you asks: the persisted store and every change to it.

An ask is what an agent declared it needs from the person (``waiting_on_you``), and
the dashboard pins it above the composer of the slot that declared it. The store is
the only source of that state: the slot payload, the owner routes, the agent routes
and the per-turn block all read it here, and nothing is read back from transcript
rows. One record per slot key and conversation (the conversation's stable
``created_at``) holds, so a conversation that reuses a slot key never touches the
record its predecessor left there:

* ``asks``: at most :data:`~kiro_crew.waiting_on_you_contract.MAX_ASKS` live asks in
  stack order, oldest declaration first. Replacing one keeps its place;
* ``retired``: asks the person retired (answered, wrote in the chat, dismissed) or
  that expired, kept whole until the agent's next turn hears of them once.

Memory first, disk before success: every check-and-mutate runs under one lock and is
written to ``waiting_on_you.json`` under the data home (off the event loop, behind a
file lock) before its caller reports success or anything is broadcast. A write that
fails puts the record back and raises, so nothing changed.

The file is agent-writable, so each slot record carries a keyed MAC under a vault
subkey. A record the gateway did not write, or one that was edited, is dropped on
load. An unreadable or oversized file loads as empty and is left alone until the next
successful write.

An incognito or temporary session's record is never written: a restart drops it.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from kiro_crew.dashboard import signed_json_store
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.waiting_on_you_contract import (
    ASK_ID_RE,
    CODE_CLEARED,
    CODE_SUPERSEDED,
    CODE_TOO_MANY_ASKS,
    MAX_ASKS,
    AskError,
)

logger = logging.getLogger(__name__)

STORE_FILENAME = "waiting_on_you.json"
STORE_MAC_PURPOSE = "waiting-on-you-store"
#: The largest file read or written; a bigger one loads as empty, unread.
STORE_FILE_MAX = 4 * 1024 * 1024
#: Records (one per slot key and conversation); a declaration that would add one
#: more is refused. Counted per record, as :data:`RETIREMENT_HEADROOM` is.
MAX_SLOTS = 2000
MAX_RETIRED = 4
#: File bytes a declaration leaves free, so retiring every pinned ask still fits:
#: a retired record adds its ``reason`` and a fresh ``ts`` to the ask (under 32
#: bytes), and a slot may gain its ``retired_dropped`` count (under 32 bytes).
RETIREMENT_HEADROOM = MAX_SLOTS * (MAX_ASKS * 32 + 32)
#: Retired records dropped past :data:`MAX_RETIRED` are counted up to this, unheard.
MAX_RETIRED_DROPPED = 999
#: The record field holding that count; absent while nothing was dropped.
RETIRED_DROPPED = "retired_dropped"
#: An ask expires this long after its last change.
ASK_TTL_SECONDS = 7 * 24 * 60 * 60
RETIRED_TTL_SECONDS = 7 * 24 * 60 * 60
#: How often the expiry sweep runs.
SWEEP_INTERVAL_SECONDS = 10 * 60

#: Why an ask left the stack, as a retired record names it.
REASON_ANSWERED = "answered"
REASON_MESSAGE = "message"
REASON_DISMISSED = "dismissed"
REASON_EXPIRED = "expired"
#: Removed by the agent itself; it keeps no retired record.
REASON_CLEARED = "cleared"

_SLOT_KEY_MAX = 512

#: A record's identity: its slot key and its conversation.
RecordKey = tuple[str, str]


class StoreUnavailable(AskError):
    def __init__(self, message: str = "the pinned asks could not be saved; try again") -> None:
        super().__init__(503, "store_unavailable", message)


class StoreFull(AskError):
    """The write would pass the file's size cap; refused, so no other slot loses an ask."""

    def __init__(self) -> None:
        super().__init__(
            507,
            "store_full",
            "too many asks are pinned across your chats to save this one: clear one "
            "with waiting_on_you_clear, or wait for an answer, then try again",
        )


def mint_ask_id() -> str:
    return "wy-" + secrets.token_hex(8)


def _read_capped(path: Path) -> str | None:
    """The store file's text, ``None`` when absent; raises ``OSError`` when unusable.

    The read itself is bounded, not only a size the file reports: the data home is
    writable by the agents, and a device or a pipe put in the file's place reports
    a size of zero, so anything but a regular file is refused.
    """
    from kiro_crew.bounded_read import bounded_read_regular_file

    try:
        data = bounded_read_regular_file(str(path), STORE_FILE_MAX + 1)
    except FileNotFoundError:
        return None
    if len(data) > STORE_FILE_MAX:
        raise _ForeignStoreFile("waiting-on-you store exceeds its size limit")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _ForeignStoreFile("waiting-on-you store is not UTF-8") from None


class _ForeignStoreFile(OSError):
    """The file in the store's place is not one the store's writer makes."""


def public_ask(ask: dict[str, Any]) -> dict[str, Any]:
    """The ask as the slot payload and the routes show it."""
    return {
        "key": ask["key"],
        "ask_id": ask["ask_id"],
        "title": ask["title"],
        "detail": ask["detail"],
        "options": [dict(o) for o in ask["options"]],
        "ts": ask["ts"],
    }


def _empty_record(slot_key: str, conversation: str, persist: bool, now: float) -> dict[str, Any]:
    return {
        "slot": slot_key,
        "conversation": conversation,
        "persist": persist,
        "updated": now,
        "asks": [],
        "retired": [],
    }


class WaitingStore:
    """Every slot's pinned asks, bounded and persisted."""

    def __init__(
        self,
        path: Path | None,
        clock: Callable[[], float] = time.time,
        *,
        key: Callable[[], bytes] | None = None,
    ) -> None:
        self._path = path
        self._clock = clock
        self._key_source = key
        self._mac_key: bytes | None = None
        self._records: dict[RecordKey, dict[str, Any]] = {}
        self._memory_only: Callable[[str, str], bool] | None = None
        self._live_conversation: Callable[[str, str], bool] | None = None
        self._on_loaded: Callable[[str], None] | None = None
        self._loaded = path is None
        self._lock = LoopBoundLock()
        #: Bytes of the file as last read or written: a write no larger is never
        #: refused for size, so a change that shrinks the file always lands.
        self._stored_bytes = 0
        #: A file the store loaded as empty is still on disk, with whatever it holds.
        self._unread_file_on_disk = False
        #: Conversations known to be memory-only whose disk copy may still exist.
        self._pending_private: set[RecordKey] = set()

    # ── persistence ──

    @property
    def loaded(self) -> bool:
        return self._loaded

    def now(self) -> float:
        """The store's clock, the one every ask's ``ts`` is read from."""
        return self._clock()

    def _store_key(self) -> bytes:
        if self._mac_key is None:
            self._mac_key = signed_json_store.store_key(
                self._path, STORE_MAC_PURPOSE, self._key_source, "waiting-on-you store"
            )
        return self._mac_key

    async def warm(self) -> bool:
        """Load the file once, off the event loop; return whether this call loaded it.

        An oversized, foreign or unverifiable file loads as empty: the gateway keeps
        serving, and the file is not rewritten until a change succeeds. A read or
        key error that may pass leaves the store unloaded instead, so no write can
        replace the records still on disk; the next call tries again. Never raises.
        """
        from kiro_crew.bounded_read import NotRegularFileError

        if self._loaded:
            return False
        path = self._path
        assert path is not None

        def _read() -> tuple[str | None, bytes | None]:
            text = _read_capped(path)
            return text, (self._store_key() if text else None)

        try:
            text, key = await asyncio.to_thread(_read)
        except (_ForeignStoreFile, NotRegularFileError):
            logger.warning(
                "waiting-on-you store is not a store file; starting empty", exc_info=True
            )
            text, key = None, None
            self._unread_file_on_disk = True
        except Exception:
            logger.warning("waiting-on-you store unreadable; will retry", exc_info=True)
            return False
        if self._loaded:
            return False
        self._stored_bytes = len(text.encode("utf-8")) if text else 0
        if text and key is not None:
            try:
                self._load_text(text, key)
            except RecursionError:
                # Nesting deeper than the parser's recursion limit: the store's own
                # writer never makes it, so the file is foreign, and it loads as empty.
                logger.warning("waiting-on-you store is nested too deeply; starting empty")
                self._records = {}
        self._loaded = True
        on_loaded = self._on_loaded
        if on_loaded is not None:
            for slot_key in self.slots_with_asks():
                on_loaded(slot_key)
        return True

    def _load_text(self, text: str, key: bytes) -> None:
        try:
            raw = json.loads(text)
        except ValueError:
            logger.warning("waiting-on-you store is not JSON; starting empty")
            return
        records = raw.get("slots") if isinstance(raw, dict) else None
        if not isinstance(records, list):
            logger.warning("waiting-on-you store has no records list; starting empty")
            return
        dropped = 0
        for item in records[:MAX_SLOTS]:
            rec = self._authentic(key, item)
            if rec is None:
                dropped += 1
                continue
            self._records[(rec["slot"], rec["conversation"])] = rec
        dropped += max(0, len(records) - MAX_SLOTS)
        if dropped:
            logger.warning("waiting-on-you store: dropped %d unverifiable record(s)", dropped)

    def _authentic(self, key: bytes, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        rec = dict(item)
        if not signed_json_store.mac_matches(key, rec, rec.pop(signed_json_store.MAC_FIELD, None)):
            return None
        slot = rec.get("slot")
        conversation = rec.get("conversation")
        if (
            not isinstance(slot, str)
            or not slot
            or len(slot) > _SLOT_KEY_MAX
            or not isinstance(conversation, str)
            or not conversation
            or len(conversation) > _SLOT_KEY_MAX
        ):
            return None
        if not all(isinstance(rec.get(k), list) for k in ("asks", "retired")):
            return None
        dropped = rec.get(RETIRED_DROPPED, 0)
        if type(dropped) is not int or not 0 <= dropped <= MAX_RETIRED_DROPPED:
            return None
        if not all(
            isinstance(a, dict) and ASK_ID_RE.fullmatch(str(a.get("ask_id"))) for a in rec["asks"]
        ):
            return None
        rec["persist"] = True
        return rec

    def serialize(self, key: bytes, slots: dict[RecordKey, dict[str, Any]] | None = None) -> str:
        """The file's text: every persisted record, most recently changed first."""
        source = self._records if slots is None else slots
        records = sorted(
            (r for r in source.values() if r.get("persist")),
            key=lambda r: r["updated"],
            reverse=True,
        )
        signed = [
            {**r, signed_json_store.MAC_FIELD: signed_json_store.record_mac(key, r)}
            for r in records
        ]
        return json.dumps({"version": 1, "slots": signed}, ensure_ascii=False)

    def bind_memory_only(self, predicate: Callable[[str, str], bool]) -> None:
        """Read whether a live conversation is memory-only at each disk write."""
        self._memory_only = predicate

    def mark_private(self, slot_key: str, conversation: str) -> None:
        """Remember that a memory-only conversation may still have a disk copy."""
        self._pending_private.add((slot_key, conversation))

    def bind_live_conversation(self, predicate: Callable[[str, str], bool]) -> None:
        """Read whether a conversation still owns its slot under the store lock."""
        self._live_conversation = predicate

    def bind_on_loaded(self, callback: Callable[[str], None]) -> None:
        """Publish each restored slot on the store's unloaded-to-loaded transition."""
        self._on_loaded = callback

    def _is_private(self, record_key: RecordKey, record: dict[str, Any]) -> bool:
        """Whether the live mode or a closed conversation keeps *record* off disk."""
        memory_only = self._memory_only
        if memory_only is not None and memory_only(record["slot"], record["conversation"]):
            return True
        if record_key not in self._pending_private:
            return False
        live_conversation = self._live_conversation
        return live_conversation is None or not live_conversation(
            record["slot"], record["conversation"]
        )

    def _is_open_persistent(self, record: dict[str, Any]) -> bool:
        """Whether *record* belongs to an open conversation whose mode persists."""
        live_conversation = self._live_conversation
        if live_conversation is None or not live_conversation(
            record["slot"], record["conversation"]
        ):
            return False
        memory_only = self._memory_only
        return memory_only is None or not memory_only(record["slot"], record["conversation"])

    async def _persist(self, slots: dict[RecordKey, dict[str, Any]], headroom: int = 0) -> None:
        """Write *slots* without private conversations; refuse unsafe growth.

        :class:`StoreFull` is raised when the file would grow and leave under
        *headroom* bytes of :data:`STORE_FILE_MAX`, past which the reader refuses it.
        The live slot mode is read here, under the store lock held by every caller.
        Conversations already known to be private stay omitted after their live slot
        closes, and their pending identities survive a failed write.
        """
        memory_only = self._memory_only
        live_private = {
            record_key
            for record_key, record in slots.items()
            if memory_only is not None and memory_only(record["slot"], record["conversation"])
        }
        self._pending_private.update(live_private)
        loosened = {
            record_key
            for record_key, record in slots.items()
            if record_key in self._pending_private and self._is_open_persistent(record)
        }
        self._pending_private -= loosened
        # Only identities this write omits are cleared: one marked during the write stays.
        omitted = set(self._pending_private)
        private_slots = {
            record_key
            for record_key, record in slots.items()
            if self._is_private(record_key, record)
        }
        restored_slots = {
            record_key
            for record_key, record in slots.items()
            if not record.get("persist") and self._is_open_persistent(record)
        }
        # An open persistent conversation's records persist before the write is tried, so
        # a failed write leaves them for the next one even after the slot closes.
        for record_key in restored_slots:
            slots[record_key]["persist"] = True
        serialized_slots = slots
        if private_slots:
            serialized_slots = dict(slots)
            for record_key in private_slots:
                serialized_slots[record_key] = {**slots[record_key], "persist": False}
        if self._path is None:
            for record_key in private_slots:
                slots[record_key]["persist"] = False
            self._pending_private -= omitted
            return
        nothing_on_disk = self._stored_bytes == 0 and not self._unread_file_on_disk
        if nothing_on_disk and not any(r.get("persist") for r in serialized_slots.values()):
            for record_key in private_slots:
                slots[record_key]["persist"] = False
            self._pending_private -= omitted
            return
        path = self._path
        try:
            key = await asyncio.to_thread(self._store_key)
            payload = self.serialize(key, serialized_slots)
        except Exception:
            logger.warning("could not persist the waiting-on-you asks", exc_info=True)
            raise StoreUnavailable() from None
        size = len(payload.encode("utf-8"))
        if size > STORE_FILE_MAX - headroom and size > self._stored_bytes:
            raise StoreFull()
        try:
            await asyncio.to_thread(signed_json_store.write_locked, path, payload)
        except Exception:
            logger.warning("could not persist the waiting-on-you asks", exc_info=True)
            raise StoreUnavailable() from None
        self._stored_bytes = size
        self._unread_file_on_disk = False
        for record_key in private_slots:
            slots[record_key]["persist"] = False
        self._pending_private -= omitted

    def _lookup(
        self, slot_key: str, conversation: str | None
    ) -> tuple[RecordKey, dict[str, Any]] | None:
        """*conversation*'s record on *slot_key*; with ``None``, the slot's latest record."""
        if conversation is not None:
            rec = self._records.get((slot_key, conversation))
            return ((slot_key, conversation), rec) if rec is not None else None
        on_slot = [(k, r) for k, r in self._records.items() if k[0] == slot_key]
        if not on_slot:
            return None
        return max(on_slot, key=lambda item: float(item[1]["updated"]))

    async def _commit(
        self,
        slot_key: str,
        conversation: str | None,
        mutate: Callable[[dict[str, Any]], Any],
        *,
        headroom: int = 0,
        require_live: bool = False,
    ) -> Any:
        """Run *mutate* on *conversation*'s record on *slot_key* and persist it; on
        failure, change nothing. Another conversation's record on the key is untouched.

        *mutate* may raise :class:`AskError` to refuse, leaving the record as it was.
        A write that would grow the file past *headroom* bytes short of the size cap,
        or add a slot past :data:`MAX_SLOTS`, is refused with :class:`StoreFull`: no
        other slot's records are dropped to make room.
        A record left empty is removed. Nothing is written when *mutate* reports no
        change (it returns a ``(result, False)`` pair). Refused while the file
        cannot be read, so no write replaces the records still on disk.
        """
        await self.warm()
        if not self._loaded:
            raise StoreUnavailable()
        async with self._lock:
            live_conversation = self._live_conversation
            if (
                require_live
                and live_conversation is not None
                and (conversation is None or not live_conversation(slot_key, conversation))
            ):
                raise AskError(404, "slot_not_found", "the tab closed during the request")
            found = self._lookup(slot_key, conversation)
            existing = found[1] if found is not None else None
            record_key = found[0] if found is not None else (slot_key, conversation or slot_key)
            rec = (
                copy.deepcopy(existing)
                if existing is not None
                else _empty_record(slot_key, record_key[1], True, 0.0)
            )
            result, changed = mutate(rec)
            private = self._is_private(record_key, rec)
            open_persistent = self._is_open_persistent(rec)
            privacy_rewrite = bool(
                existing
                and (
                    (existing.get("persist") and private)
                    or (not existing.get("persist") and open_persistent)
                )
            )
            if not changed and not privacy_rewrite and not self._pending_private:
                return result
            if changed:
                rec["updated"] = self._clock()
            candidate = dict(self._records)
            candidate[record_key] = rec
            if not (rec["asks"] or rec["retired"]):
                del candidate[record_key]
            if len(candidate) > MAX_SLOTS:
                raise StoreFull()
            was_written = bool(existing and existing.get("persist"))
            if rec.get("persist") or was_written or open_persistent or self._pending_private:
                try:
                    await self._persist(candidate, headroom)
                except (StoreUnavailable, StoreFull):
                    if changed:
                        raise
                    return result
            self._records = candidate
            return result

    async def rewrite_for_live_mode(self, slot_key: str, conversation: str) -> None:
        """Reconcile a conversation's record with its current live mode.

        Its identity is retained before the store loads, so a transient read or write
        failure cannot lose the cleanup when the live slot closes.
        """
        record_key = (slot_key, conversation)
        self.mark_private(slot_key, conversation)
        await self.warm()
        if not self._loaded:
            raise StoreUnavailable()
        async with self._lock:
            found = self._lookup(slot_key, conversation)
            record = (
                found[1] if found is not None else _empty_record(slot_key, conversation, True, 0.0)
            )
            if self._is_open_persistent(record):
                self._pending_private.discard(record_key)
                return
            if found is not None:
                found[1]["persist"] = False
            if found is None and not self._pending_private:
                return
            await self._persist(self._records)

    # ── reads ──

    def asks(self, slot_key: str, conversation: str | None = None) -> list[dict[str, Any]]:
        """This conversation's live asks in stack order, as its slot payload shows them."""
        found = self._lookup(slot_key, conversation)
        if found is None:
            return []
        rec = found[1]
        now = self._clock()
        return [public_ask(a) for a in rec["asks"] if now - a["ts"] < ASK_TTL_SECONDS]

    def has_any(self, slot_key: str, conversation: str | None = None) -> bool:
        found = self._lookup(slot_key, conversation)
        return bool(found and (found[1]["asks"] or found[1]["retired"]))

    def slots_with_asks(self) -> list[str]:
        """Slot keys with a record that currently has at least one unexpired ask."""
        now = self._clock()
        return sorted(
            {
                slot_key
                for (slot_key, _conversation), rec in self._records.items()
                if any(now - ask["ts"] < ASK_TTL_SECONDS for ask in rec["asks"])
            }
        )

    def snapshot_for_turn(self, slot_key: str, conversation: str | None = None) -> dict[str, Any]:
        """A copy of this conversation's live asks and retired records."""
        found = self._lookup(slot_key, conversation)
        if found is None:
            return _empty_record(slot_key, conversation or slot_key, True, 0.0)
        return copy.deepcopy(found[1])

    # ── agent changes ──

    async def declare(
        self,
        slot_key: str,
        ask: dict[str, Any],
        *,
        conversation: str | None = None,
    ) -> tuple[dict[str, Any], bool, list[str]]:
        """Pin *ask* (validated, redacted) on *slot_key*: ``(public, changed, keys)``.

        A pinned key is replaced in place with a new ``ask_id``. An identical
        declaration changes nothing and keeps its ``ask_id``. A fifth new key is
        refused with the pinned keys listed. The live slot mode is enforced by the
        store's single disk-write choke point. A declaration that would grow the file
        to within :data:`RETIREMENT_HEADROOM` bytes of its cap, or add a slot past
        :data:`MAX_SLOTS`, is refused with :class:`StoreFull`, so retiring every ask
        already pinned still fits.
        """

        def _mutate(rec: dict[str, Any]) -> tuple[tuple[dict[str, Any], bool, list[str]], bool]:
            now = self._clock()
            for i, live in enumerate(rec["asks"]):
                if live["key"] != ask["key"]:
                    continue
                same = all(live[f] == ask[f] for f in ("title", "detail", "options"))
                if same and now - live["ts"] < ASK_TTL_SECONDS:
                    return (public_ask(live), False, _keys(rec)), False
                rec["asks"][i] = _new_ask(ask, now)
                return (public_ask(rec["asks"][i]), True, _keys(rec)), True
            if len(rec["asks"]) >= MAX_ASKS:
                keys = _keys(rec)
                raise AskError(
                    409,
                    CODE_TOO_MANY_ASKS,
                    f"{MAX_ASKS} asks are already pinned ({', '.join(keys)}): clear one "
                    "with waiting_on_you_clear or replace one by its key",
                    keys=keys,
                )
            rec["asks"].append(_new_ask(ask, now))
            return (public_ask(rec["asks"][-1]), True, _keys(rec)), True

        result: tuple[dict[str, Any], bool, list[str]] = await self._commit(
            slot_key,
            conversation,
            _mutate,
            headroom=RETIREMENT_HEADROOM,
            require_live=conversation is not None,
        )
        return result

    async def clear(
        self,
        slot_key: str,
        keys: list[str] | None,
        *,
        conversation: str | None = None,
    ) -> list[dict[str, Any]]:
        """Remove *keys* (every ask when ``None``) from *slot_key*; returns those removed.

        The agent's own clear keeps no retired record: the agent already knows.
        """

        def _mutate(rec: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
            gone = [a for a in rec["asks"] if keys is None or a["key"] in keys]
            if not gone:
                return [], False
            rec["asks"] = [a for a in rec["asks"] if a not in gone]
            return [dict(a, reason=REASON_CLEARED) for a in gone], True

        result: list[dict[str, Any]] = await self._commit(slot_key, conversation, _mutate)
        return result

    async def retire_all(
        self,
        slot_key: str,
        reason: str,
        *,
        conversation: str | None = None,
        keep: frozenset[str] = frozenset(),
        only: frozenset[str] | None = None,
        before: float | None = None,
    ) -> list[dict[str, Any]]:
        """Retire every ask of *slot_key* with *reason*, keeping each as a retired record.

        Asks whose id is in *keep* stay pinned: an answer to them is already on its
        way, and its own row retires them and names them. With *only*, just those
        ids retire: the asks pinned when the owner wrote, so one declared while
        this retirement waited for the store stays pinned. With *before*, every ask
        last declared by then retires too: the store had not loaded when the owner
        wrote, so that time is all that says what they saw.
        """

        def _targets(ask: dict[str, Any]) -> bool:
            if only is None and before is None:
                return True
            return (only is not None and ask["ask_id"] in only) or (
                before is not None and ask["ts"] <= before
            )

        def _mutate(rec: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
            gone = [a for a in rec["asks"] if a["ask_id"] not in keep and _targets(a)]
            if not gone:
                return [], False
            rec["asks"] = [a for a in rec["asks"] if a not in gone]
            for ask in gone:
                _add_retired(rec, ask, reason, self._clock())
            return [dict(a, reason=reason) for a in gone], True

        result: list[dict[str, Any]] = await self._commit(slot_key, conversation, _mutate)
        return result

    async def retire(
        self,
        slot_key: str,
        ask_id: str,
        reason: str,
        *,
        conversation: str | None = None,
    ) -> dict[str, Any] | None:
        """Retire the live ask *ask_id* with *reason*; ``None`` when it is not pinned.

        Idempotent: the row that answered an ask and the turn it opens both call it.
        """

        def _mutate(rec: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
            live = next((a for a in rec["asks"] if a["ask_id"] == ask_id), None)
            if live is None:
                return None, False
            rec["asks"].remove(live)
            _add_retired(rec, live, reason, self._clock())
            return dict(live, reason=reason), True

        result: dict[str, Any] | None = await self._commit(slot_key, conversation, _mutate)
        return result

    async def turn_view(
        self, slot_key: str, conversation: str | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """The live asks and the unheard retired records, read in one step: ``(pinned,
        retired, dropped)``.

        Read under the store's lock, after any change still saving, so an ask is never
        pinned and closed at once. Nothing is removed: :meth:`acknowledge_retired`
        removes the records once the turn that shows them reaches the agent.
        """
        await self.warm()
        if not self._loaded:
            return [], [], 0
        async with self._lock:
            found = self._lookup(slot_key, conversation)
            if found is None:
                return [], [], 0
            rec = found[1]
            now = self._clock()
            pinned = [public_ask(a) for a in rec["asks"] if now - a["ts"] < ASK_TTL_SECONDS]
            return pinned, copy.deepcopy(rec["retired"]), int(rec.get(RETIRED_DROPPED, 0))

    async def acknowledge_retired(
        self,
        slot_key: str,
        shown: list[dict[str, Any]],
        dropped: int,
        *,
        conversation: str | None = None,
    ) -> None:
        """Remove the retired records a turn showed the agent, and the count it showed.

        Only those: a record retired while that turn was being prepared stays unheard.
        """
        shown_ids = {_retired_identity(r) for r in shown}

        def _mutate(rec: dict[str, Any]) -> tuple[None, bool]:
            kept = [r for r in rec["retired"] if _retired_identity(r) not in shown_ids]
            remaining = max(0, int(rec.get(RETIRED_DROPPED, 0)) - dropped)
            if kept == rec["retired"] and remaining == rec.get(RETIRED_DROPPED, 0):
                return None, False
            rec["retired"] = kept
            if remaining:
                rec[RETIRED_DROPPED] = remaining
            else:
                rec.pop(RETIRED_DROPPED, None)
            return None, True

        await self._commit(slot_key, conversation, _mutate)

    # ── owner changes ──

    def _find(self, rec: dict[str, Any], key: str, ask_id: str) -> dict[str, Any]:
        """The live ask *key* if it is still declaration *ask_id*, else the 409 why not."""
        live = next((a for a in rec["asks"] if a["key"] == key), None)
        if live is not None and live["ask_id"] == ask_id:
            return live
        if live is not None:
            raise AskError(409, CODE_SUPERSEDED, "the agent replaced this ask")
        raise AskError(409, CODE_CLEARED, "this ask is no longer pinned")

    async def dismiss(
        self,
        slot_key: str,
        key: str,
        ask_id: str,
        *,
        conversation: str | None = None,
    ) -> dict[str, Any]:
        """The owner's ✕: remove the ask, keep a retired record ``dismissed``."""

        def _mutate(rec: dict[str, Any]) -> tuple[dict[str, Any], bool]:
            live = self._find(rec, key, ask_id)
            rec["asks"].remove(live)
            _add_retired(rec, live, REASON_DISMISSED, self._clock())
            return live, True

        result: dict[str, Any] = await self._commit(slot_key, conversation, _mutate)
        return result

    async def forget(self, slot_key: str, conversation: str) -> bool:
        """Remove exactly *conversation*'s record on *slot_key*; ``True`` if it went."""
        # Loaded first: a record still on disk only would come back with the load.
        await self.warm()
        if not self._loaded:
            raise StoreUnavailable()
        # Always through the lock: a declaration whose write is still pending has not
        # published its record yet, and must land before it is removed.
        async with self._lock:
            doomed = [
                record_key for record_key in self._records if record_key == (slot_key, conversation)
            ]
            if not doomed:
                if self._pending_private:
                    await self._persist(self._records)
                return False
            candidate = dict(self._records)
            for record_key in doomed:
                del candidate[record_key]
            if self._pending_private or any(
                self._records[record_key].get("persist") for record_key in doomed
            ):
                await self._persist(candidate)
            self._records = candidate
            return True

    # ── housekeeping ──

    async def expire_due(
        self, slot_key: str, *, conversation: str | None = None
    ) -> list[dict[str, Any]]:
        """Expire *slot_key*'s asks past their 7 days now, as :meth:`sweep` would.

        A declaration runs this first, so an ask the slot already hides as expired
        never counts toward its limit between sweeps. Returns the expired asks.
        """

        def _mutate(rec: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
            now = self._clock()
            gone = [a for a in rec["asks"] if now - a["ts"] >= ASK_TTL_SECONDS]
            if not gone:
                return [], False
            rec["asks"] = [a for a in rec["asks"] if a not in gone]
            for ask in gone:
                _add_retired(rec, ask, REASON_EXPIRED, now)
            return gone, True

        result: list[dict[str, Any]] = await self._commit(slot_key, conversation, _mutate)
        return result

    async def sweep(self) -> dict[RecordKey, list[dict[str, Any]]]:
        """Expire asks 7 days after their last change and prune old records.

        Returns ``{(slot_key, conversation): [expired asks]}``. Expired asks become
        retired records.
        """
        await self.warm()
        if not self._loaded:
            return {}
        expired: dict[RecordKey, list[dict[str, Any]]] = {}
        async with self._lock:
            candidate = copy.deepcopy(self._records)
            now = self._clock()
            changed = False
            for record_key, rec in list(candidate.items()):
                gone = [a for a in rec["asks"] if now - a["ts"] >= ASK_TTL_SECONDS]
                for ask in gone:
                    rec["asks"].remove(ask)
                    _add_retired(rec, ask, REASON_EXPIRED, now)
                if gone:
                    expired[record_key] = gone
                kept_retired = [r for r in rec["retired"] if now - r["ts"] < RETIRED_TTL_SECONDS]
                if gone or kept_retired != rec["retired"]:
                    changed = True
                    if len(kept_retired) < len(rec["retired"]):
                        # The dropped records were older still, so they are past it too.
                        rec.pop(RETIRED_DROPPED, None)
                    rec["retired"] = kept_retired
                    rec["updated"] = now
                if not (rec["asks"] or rec["retired"]):
                    del candidate[record_key]
            privacy_rewrite = any(
                (rec.get("persist") and self._is_private(record_key, rec))
                or (not rec.get("persist") and self._is_open_persistent(rec))
                for record_key, rec in candidate.items()
            )
            if not changed and not privacy_rewrite and not self._pending_private:
                return {}
            try:
                await self._persist(candidate)
            except (StoreUnavailable, StoreFull):
                return {}
            self._records = candidate
        return expired


def _keys(rec: dict[str, Any]) -> list[str]:
    return [a["key"] for a in rec["asks"]]


def _new_ask(ask: dict[str, Any], now: float) -> dict[str, Any]:
    return {
        "key": ask["key"],
        "ask_id": mint_ask_id(),
        "title": ask["title"],
        "detail": ask["detail"],
        "options": [dict(o) for o in ask["options"]],
        "ts": now,
    }


def _retired_identity(record: dict[str, Any]) -> tuple[Any, Any, Any]:
    return record.get("ask_id"), record.get("reason"), record.get("ts")


def _add_retired(rec: dict[str, Any], ask: dict[str, Any], reason: str, now: float) -> None:
    rec["retired"].append(
        {
            "key": ask["key"],
            "ask_id": ask["ask_id"],
            "title": ask["title"],
            "detail": ask["detail"],
            "options": [dict(o) for o in ask["options"]],
            "reason": reason,
            "ts": now,
        }
    )
    overflow = len(rec["retired"]) - MAX_RETIRED
    if overflow > 0:
        del rec["retired"][:overflow]
        rec[RETIRED_DROPPED] = min(MAX_RETIRED_DROPPED, rec.get(RETIRED_DROPPED, 0) + overflow)


_STORES: dict[Path, WaitingStore] = {}
_PRIVACY_TASKS: set[asyncio.Task[Any]] = set()


def store_for_home() -> WaitingStore:
    """The one store of the data home this process runs under."""
    # A module import, not a from-import: every slot row calls this, and a from-import
    # probes the config facade's ``__path__`` once per call.
    import kiro_crew.config.loader as _config_loader

    path = Path(_config_loader.config_dir()) / STORE_FILENAME
    store = _STORES.get(path)
    if store is None:
        store = _STORES[path] = WaitingStore(path)
    return store


def store_for(state: Any) -> WaitingStore:
    """The store attached to this gateway's dashboard state (the data home's own)."""
    store = getattr(state, "_waiting_on_you_store", None)
    if not isinstance(store, WaitingStore):
        store = store_for_home()
        state._waiting_on_you_store = store

    def _memory_only(slot_key: str, conversation: str) -> bool:
        slot = (getattr(state, "_slots", None) or {}).get(slot_key)
        return bool(
            slot is not None
            and str(getattr(slot, "created_at", slot_key)) == conversation
            and getattr(slot, "is_restricted", False)
        )

    def _live_conversation(slot_key: str, conversation: str) -> bool:
        slot = (getattr(state, "_slots", None) or {}).get(slot_key)
        return bool(slot is not None and str(getattr(slot, "created_at", "") or "") == conversation)

    store.bind_memory_only(_memory_only)
    store.bind_live_conversation(_live_conversation)

    def _push_loaded(slot_key: str) -> None:
        from kiro_crew.dashboard.waiting_on_you_events import push

        push(state, slot_key)

    store.bind_on_loaded(_push_loaded)
    return store


def live_mode_restored(state: Any, slot_key: str, conversation: str) -> None:
    """Reconcile pinned asks after an open conversation returns to persistent mode."""
    store = store_for(state)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _rewrite() -> None:
        try:
            await store.warm()
            if not store.loaded:
                raise StoreUnavailable()
            async with store._lock:
                found = store._lookup(slot_key, conversation)
                record_key = (slot_key, conversation)
                if record_key not in store._pending_private and (
                    found is None or found[1].get("persist")
                ):
                    return
                await store._persist(store._records)
        except AskError:
            logger.warning("could not restore waiting-on-you ask persistence", exc_info=True)

    task = loop.create_task(_rewrite())
    _PRIVACY_TASKS.add(task)
    task.add_done_callback(_PRIVACY_TASKS.discard)


def live_mode_tightened(state: Any, slot_key: str, conversation: str) -> None:
    """Remember a private conversation and trigger the ordinary store rewrite.

    With no running event loop, the next store sweep removes the marked
    conversation's disk copy even after its slot closes.
    """
    store = store_for(state)
    store.mark_private(slot_key, conversation)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _rewrite() -> None:
        try:
            await store.rewrite_for_live_mode(slot_key, conversation)
        except AskError:
            logger.warning("could not make waiting-on-you asks memory-only", exc_info=True)

    task = loop.create_task(_rewrite())
    _PRIVACY_TASKS.add(task)
    task.add_done_callback(_PRIVACY_TASKS.discard)


def slot_payload(slot_key: str, conversation: str) -> list[dict[str, Any]]:
    """This conversation's ``waiting_on_you`` slot field. No I/O."""
    try:
        return store_for_home().asks(slot_key, conversation)
    except Exception:
        logger.debug("waiting-on-you payload unavailable for %s", slot_key, exc_info=True)
        return []
