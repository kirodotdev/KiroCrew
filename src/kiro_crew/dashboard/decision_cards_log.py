"""The changes to the decision cards since their file was last written whole.

``decision_cards.json`` holds every open card with its page, so writing it for each change
costs all the pages for one card's new status. A change is appended here instead, to
``decision_cards.log`` beside it: one signed line per card that changed. A card whose page
and pictures the file or an earlier line already holds is written without them. A restart reads the file and
applies the lines in order.

Every line names the file it follows (the file's ``id``, new on each whole write), so a line
of an older file, or a file put back from a copy, never mixes with another's changes. The
store writes the file whole again once the log has grown past it (:data:`LOG_MIN_BYTES`), so
over time a change costs about twice its own size and a restart reads at most two files' worth.

A gateway from before the log reads and writes only the file. So a planned stop puts the log's
changes into the file (:func:`fold_at_exit`), and a log whose file such a gateway has written
since is kept under another name and not applied (:func:`of_file`).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.dashboard import signed_json_store
from kiro_crew.dashboard.decision_cards_gate import LONG_PARTS
from kiro_crew.dashboard.decision_cards_kept import KEPT_KEY

logger = logging.getLogger(__name__)

LOG_SUFFIX = ".log"
#: The log may always grow to this before the file is written whole again.
LOG_MIN_BYTES = 1024 * 1024


def log_path(store: Path) -> Path:
    return store.with_suffix(LOG_SUFFIX)


def change(filed: dict[str, Any] | None, live: dict[str, Any] | None, cid: str) -> list[dict]:
    """What turns the card *filed* on disk into *live*; ``None`` is a card that is not there."""
    if live is None:
        return [{"gone": cid}] if filed is not None else []
    if filed is None:
        return [{"card": live}]
    if filed["created"] != live["created"]:
        # Withdrawn and opened again under its id: a new card, last in the list.
        return [{"gone": cid}, {"card": live}]
    if any(filed.get(k) != live.get(k) for k in LONG_PARTS) or not any(
        live.get(k) for k in LONG_PARTS
    ):
        return [{"card": live}]
    return [{"card": {k: v for k, v in live.items() if k not in LONG_PARTS}, "page": "kept"}]


def lines(key: bytes, file_id: str, first: int, changes: list[dict]) -> str:
    """*changes* as signed log lines, numbered from *first*."""
    out = []
    for n, item in enumerate(changes, first):
        body = {"file": file_id, "n": n, **item}
        body[signed_json_store.MAC_FIELD] = signed_json_store.record_mac(key, body)
        out.append(json.dumps(body, ensure_ascii=False) + "\n")
    return "".join(out)


def append_locked(path: Path, text: str) -> None:
    """Add *text* to the log at *path*, synced, owner-only, under the log's own lock.

    A write that fails is cut off again, so a change its caller rolls back is not there
    after a restart.
    """
    from kiro_crew.atomic_write import fsync_dir
    from kiro_crew.platform_compat import file_lock, open_create_or_existing

    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    lock = open_create_or_existing(str(path.with_name(path.name + ".lock")), os.O_RDWR, 0o600)
    try:
        with file_lock(lock, exclusive=True):
            fd = open_create_or_existing(str(path), os.O_RDWR, 0o600)
            try:
                start = os.lseek(fd, 0, os.SEEK_END)
                data = memoryview(text.encode("utf-8"))
                try:
                    while data:
                        data = data[os.write(fd, data) :]
                    os.fsync(fd)
                except BaseException:
                    os.ftruncate(fd, start)
                    raise
            finally:
                os.close(fd)
            if fresh:
                fsync_dir(path.parent, best_effort=True)
    finally:
        os.close(lock)


def read(store: Path, file_max: int) -> bytes:
    """The bytes of the log of the file at *store*, ``b""`` when there is none.

    ``OSError`` when it is longer than any this store writes, the file being at most
    *file_max* bytes.
    """
    from kiro_crew.bounded_read import bounded_read

    limit = max(file_max, LOG_MIN_BYTES)
    try:
        with log_path(store).open("rb") as fh:
            data = bounded_read(fh, limit + 1)
    except FileNotFoundError:
        return b""
    if len(data) > limit:
        raise OSError("decision cards log exceeds its size limit")
    return data


def of_file(store: Path, text: str | None, file_max: int) -> bytes:
    """The log of the file at *store*, whose content is *text* (``None``: there is no file).

    The file wins over a log that follows another one: an older gateway wrote the file since,
    or this one stopped between writing it whole and removing the log. That log is kept under
    another name, never deleted. ``OSError`` when it cannot be read or renamed.
    """
    from kiro_crew.atomic_write import rename_with_retry

    data = read(store, file_max)
    named = _FILE_ID.match(text or "")
    if not data or (named and f'{{"file": "{named[1]}", '.encode() in data):
        return data
    log = log_path(store)
    kept = log.with_name(f"{log.name}.unused-{time.time_ns()}")
    rename_with_retry(log, kept)
    logger.warning(
        "decision cards: the change log follows another decision_cards.json than the one on "
        "disk, so its changes were not applied; it is kept as %s",
        kept,
    )
    return b""


#: The longest a stopping gateway waits for :func:`fold_at_exit`'s write. Under the limit
#: the exit gives all such steps (``PRE_EXEC_STOP_TIMEOUT_SECS``, 10 s).
FOLD_SECS = 5.0


def fold_at_exit(store: Any) -> None:
    """At a planned stop or restart of this process, put *store*'s log into its file.

    Then an older gateway started on the same data finds every card as it was left. A stop
    that is killed runs none of this, and one whose write fails or takes longer than
    :data:`FOLD_SECS` leaves the file or the log to hold each change, for this version.
    """
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    register_pre_exec_stop("Decision cards log", lambda: _fold_in_time(store))


async def _fold_in_time(store: Any) -> None:
    # Waited for, not cancelled: a cancelled write goes on in its thread with the store's
    # write lock let go, and could land over a newer one.
    folding = asyncio.ensure_future(_fold(store))
    done, _ = await asyncio.wait({folding}, timeout=FOLD_SECS)
    if not done:
        logger.warning("decision cards: still writing after %.0fs; stopping anyway", FOLD_SECS)
    elif folding.exception() is not None or not folding.result():
        logger.warning(
            "decision cards: the change log could not be put into decision_cards.json; it stays",
            exc_info=folding.exception(),
        )


async def _fold(store: Any) -> bool:
    # A change made after this, while the process ends, goes into the file too.
    store._files.whole_only = True
    await store.warm()
    async with store.changing():
        return not await asyncio.to_thread(store._files.has_log) or await store.flush(fold=True)


def apply(
    cards: dict[str, dict[str, Any]],
    data: bytes,
    key: bytes,
    file_id: str,
    valid_id: Callable[[object], bool],
) -> int | None:
    """Apply the log *data* to the *cards* of the file *file_id*, in place.

    Returns the number of the last line, so the next change goes after it, or ``None``
    when the log cannot be added to: a torn last line, or one this gateway did not sign.
    Such a line is left out and the rest still count, as one bad record of the file is.
    """
    last, clean = 0, not data or data.endswith(b"\n")
    for raw in data.split(b"\n"):
        if not raw:
            continue
        try:
            line = signed_json_store.verified(key, json.loads(raw.decode("utf-8")))
        except ValueError:
            line = None
        if line is None:
            clean = False
            continue
        if line.get("file") != file_id:
            continue
        number, card = line.get("n"), line.get("card")
        if not isinstance(number, int) or number <= last:
            clean = False
            continue
        last = number
        if card is None:
            cards.pop(str(line.get("gone")), None)
            continue
        if not isinstance(card, dict) or not valid_id(card.get("card_id")):
            clean = False
            continue
        cid = card["card_id"]
        if line.get("page") == "kept":
            held = cards.get(cid)
            if held is None:
                # The line that opened it is lost: a card without its evidence is not shown.
                clean = False
                continue
            card = {**card, **{k: held[k] for k in LONG_PARTS if k in held}}
        cards[cid] = card
    return last if clean else None


#: The start of a file this store wrote whole: what names it to its log.
_FILE_ID = re.compile(r'\{"version": 1, "id": "([0-9a-f]{32})", ')


@dataclass
class Write:
    """One write of the store: where, what, and what the file holds of each card after it."""

    path: Path
    text: str
    #: The cards as filed: every one after a whole write, else only those that changed
    #: (``None`` for one that left).
    filed: dict[str, dict[str, Any] | None]
    #: The whole file's new id, or ``""`` when the change goes to the log.
    file_id: str = ""
    lines: int = 0


class Files:
    """Where the next change of the store at *path* is written: the log, or the whole file.

    Whole when there is no file yet, when it has no id or its log cannot be added to, after
    a write that failed, and once the log has outgrown the file.
    """

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._id = ""
        self._last = self._log_bytes = self._file_bytes = 0
        self._sizes: dict[str, tuple[tuple[Any, ...], int]] = {}
        #: Set when the process is ending (:func:`fold_at_exit`): no more lines for the log.
        self.whole_only = False

    def has_log(self) -> bool:
        return self._path is not None and log_path(self._path).exists()

    def load(
        self,
        text: str,
        data: bytes,
        key: bytes,
        valid_id: Callable[[object], bool],
    ) -> OrderedDict[str, dict[str, Any]] | None:
        """The cards of the file's *text* with the log's *data* applied; ``None`` when the
        text is not a store. A record this gateway did not write is left out."""
        stored = signed_json_store.stored_list(text, "cards")
        if stored is None:
            return None
        cards: OrderedDict[str, dict[str, Any]] = OrderedDict()
        for item in stored:
            rec = signed_json_store.verified(key, item)
            if rec is not None and valid_id(rec.get("card_id")):
                cards[rec["card_id"]] = rec
        if len(cards) < len(stored):
            logger.warning("decision cards store: dropped record(s) it did not write")
        named = _FILE_ID.match(text)
        last = apply(cards, data, key, named[1], valid_id) if named else None
        if named and last is not None:
            self._id, self._last = named[1], last
            self._log_bytes, self._file_bytes = len(data), len(text.encode("utf-8"))
        return cards

    def plan(
        self,
        key: bytes,
        cards: dict[str, dict[str, Any]],
        filed: dict[str, dict[str, Any]],
        changed: Iterable[str],
        whole: Callable[..., str],
    ) -> Write:
        """What to write so that the disk holds *cards*, of which *changed* are not *filed*."""
        assert self._path is not None
        if self._id and not self.whole_only:
            after = {cid: copy.deepcopy(cards.get(cid)) for cid in changed}
            steps = [s for cid, rec in after.items() for s in change(filed.get(cid), rec, cid)]
            text = lines(key, self._id, self._last + 1, steps)
            room = max(LOG_MIN_BYTES, self._file_bytes)
            if self._log_bytes + len(text.encode("utf-8")) <= room:
                return Write(log_path(self._path), text, after, lines=len(steps))
        every: dict[str, dict[str, Any] | None] = {
            cid: copy.deepcopy(rec) for cid, rec in cards.items()
        }
        file_id = uuid.uuid4().hex
        return Write(self._path, whole(key, file_id=file_id), every, file_id)

    def wrote(self, done: Write, filed: OrderedDict[str, dict[str, Any]]) -> None:
        """*done* is on disk: *filed* becomes what the disk holds."""
        size = len(done.text.encode("utf-8"))
        if done.file_id:
            filed.clear()
            self._sizes = {c: s for c, s in self._sizes.items() if c in done.filed}
            self._id, self._last, self._log_bytes, self._file_bytes = done.file_id, 0, 0, size
        else:
            self._last += done.lines
            self._log_bytes += size
        for cid, rec in done.filed.items():
            held = filed.get(cid)
            if rec is None or (held is not None and held["created"] != rec["created"]):
                filed.pop(cid, None)
            if rec is None:
                self._sizes.pop(cid, None)
            else:
                filed[cid] = rec

    def names_an_answer(self) -> bool:
        """Whether the files on disk hold a waiting answer, one since taken off included."""
        if self._path is None:
            return False
        mark = f'"{KEPT_KEY}": {{'.encode()
        found = [p.read_bytes() for p in (self._path, log_path(self._path)) if p.exists()]
        return any(mark in data for data in found)

    def lost(self) -> None:
        """A write failed or was abandoned: what the log holds is not known. Write whole next."""
        self._id = ""

    def size(self, cards: Collection[dict[str, Any]], measure: Callable[[dict], int]) -> int:
        """The sum of *measure* over *cards*, each measured once until it changes."""
        total, seen = 0, self._sizes
        for rec in cards:
            stamp = tuple(rec.get(k) for k in ("open_id", "status", "reopen", "after", KEPT_KEY))
            known = seen.get(rec["card_id"])
            if known is None or known[0] != stamp:
                known = seen[rec["card_id"]] = (stamp, measure(rec))
            total += known[1]
        return total
