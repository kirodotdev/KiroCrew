"""The ends of schedule wakes the Receiver still owes Scheduling (``ChatWakes.ended``).

When a schedule's row starts its turn, or leaves the inbox with none, the Receiver writes
the end it owes into :data:`FILE_NAME`, beside the schedules' store, before it acks that
row. Once the turn ended it reports the end and drops the record. A report that fails stays
and is tried again at each later report and at the next start, so a restart, a crash or a
store that cannot be written loses no end. A turn that a stop or a crash cut before it ended
is reported at the next start as ``cut``: a quiet-time job then counts no wake, as before.
An end Scheduling answers ``not_found`` (its job is finished or never was) is dropped;
``unavailable`` keeps it, also for an unsigned row whose send's answer is not kept yet.

Only a schedule's rows (``wake_rights.WAKE_TYPE``) are owed: no other sender's row ends a
schedule's wait.

Each change reads the file again under its lock and writes it whole (``scheduling.pending.update``),
so two gateways on one data home keep each other's records. Each record names the Receiver
that owes it, which holds a lock file of its own (:data:`OWNERS_DIRNAME`) while it runs: the
lock is gone with its process, so a record whose owner's lock can be taken is a gone
owner's, whatever process holds that PID now. Only such a record is cut or reported by
another Receiver.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from kiro_crew.portable_events.api import Fault

logger = logging.getLogger(__name__)

FILE_NAME = "owed.json"
#: How many ends are kept at most; past it the oldest goes.
OWED_MAX = 1000

Report = Callable[[str, dict[str, Any]], Awaitable[None]]

#: The folder of the owners' lock files, beside the schedules' store.
OWNERS_DIRNAME = "owed-owners"


class OwedEnds:
    """The owed ends of one Receiver, ``{row id: {"signed", "at", "done", "outcome",
    "owner"}}``, as last read or written (:attr:`_rows`). *done* says the turn ended (or
    there was none); a record without it whose owner is gone was cut."""

    def __init__(self, report: Report) -> None:
        self._report = report
        self._rows: dict[str, dict[str, Any]] | None = None
        #: The ids reported or waited on here now.
        self._busy: set[str] = set()
        #: Ended turns whose ``done`` is not on disk yet: written before they are reported.
        self._unsaved: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        #: Who owes this one's records, and the lock it holds while it runs.
        self._owner = secrets.token_hex(8)
        self._held: contextlib.ExitStack | None = None

    async def owe(
        self,
        row_id: str,
        *,
        signed: bool,
        turn: asyncio.Task[Any] | None,
        outcome: dict[str, Any],
    ) -> None:
        """Owe the end of the row *row_id* (its signed event id, else its delivery id): on
        disk when this returns, so the caller acks after. Reported once *turn*, if any,
        ended. A record of it that is there already stands: a row handed over again owes
        nothing new. Raises ``OSError`` when it cannot be written: then the row must not be
        acked."""
        await self._hold()
        record = {
            "signed": signed,
            "at": time.time(),
            "done": turn is None,
            "outcome": dict(outcome),
            "owner": self._owner,
        }

        def put(rows: dict[str, Any]) -> bool:
            if isinstance(rows.get(row_id), dict):
                return False
            rows[row_id] = record
            return True

        reserved = row_id not in self._busy
        # Reserved first, so no retry reports it while its turn runs.
        self._busy.add(row_id)
        try:
            await self._update(put)
            added = isinstance(self._rows, dict) and self._rows.get(row_id) == record
        except BaseException:
            if reserved:
                self._busy.discard(row_id)
            raise
        if not added:
            if reserved:
                self._busy.discard(row_id)
            # Handed over again: a gone owner's turn of it is settled now, a live one's left.
            self._keep(self.retry())
            return
        self._keep(self._after(row_id, turn))

    def _keep(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work, name="wake-owed")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def recover(self) -> None:
        """At start, and whenever an end may have become reportable: :meth:`retry`."""
        await self.retry()

    async def retry(self) -> None:
        """Write the ``done`` this Receiver could not write yet; count as cut the running
        turns of an owner that is gone; then report each end owed whose turn ended, of this
        Receiver or of a gone owner, that nothing here waits on or reports now. A store
        that cannot be written is tried again at the next call."""
        try:
            await self._hold()
        except OSError as exc:
            logger.warning("chat wakes: owed ends not read (%s)", exc.strerror)
            return
        unsaved = set(self._unsaved)
        gone: set[object] = set()

        def settle(rows: dict[str, Any]) -> None:
            for row in rows.values():
                if isinstance(row, dict):
                    row["owner"] = _owner_of(row)
                    if not isinstance(row.get("outcome"), dict):
                        row["outcome"] = {}
            owners = {row["owner"] for row in rows.values() if isinstance(row, dict)}
            gone.update(owner for owner in owners if self._gone(owner))
            for row_id, row in rows.items():
                if not isinstance(row, dict):
                    continue
                if row_id in unsaved:
                    row["done"] = True
                elif not row.get("done") and row.get("owner") in gone:
                    row["outcome"] = {**row["outcome"], "cut": True}
                    row["done"] = True

        try:
            await self._update(settle)
        except OSError as exc:
            logger.warning("chat wakes: owed ends not read (%s)", exc.strerror)
            return
        self._unsaved -= unsaved
        rows = self._rows or {}
        ready = [
            row_id
            for row_id, row in rows.items()
            if row_id not in self._busy
            and row.get("done")
            and (row.get("owner") == self._owner or row.get("owner") in gone)
        ]
        for row_id in ready:
            self._busy.add(row_id)
            try:
                await self._send(row_id)
            finally:
                self._busy.discard(row_id)
        await asyncio.to_thread(
            _tidy_owners, {_owner_of(row) for row in rows.values()} | {self._owner}
        )

    async def owes(self, ids: set[str]) -> bool:
        """Whether a record, of any owner, names one of *ids*: an end some Receiver reports.
        A file that cannot be read is a yes."""
        from kiro_crew.scheduling import pending

        try:
            rows = await asyncio.to_thread(pending.read_json, _path())
        except OSError:
            return True
        return any(isinstance(rows.get(i), dict) for i in ids)

    def cancel(self) -> list[asyncio.Task[None]]:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        held, self._held = self._held, None
        if held is not None:
            held.close()  # Its records are a gone owner's from now on.
        return tasks

    async def _after(self, row_id: str, turn: asyncio.Task[Any] | None) -> None:
        try:
            if turn is not None:
                # Cancelled by a stop before the turn ended: the record stays, cut.
                await asyncio.wait({turn})

                def done(rows: dict[str, Any]) -> None:
                    if isinstance(rows.get(row_id), dict):
                        rows[row_id]["done"] = True

                try:
                    # On disk before the report: a stop during it is no cut.
                    await self._update(done)
                except OSError as exc:
                    logger.warning("chat wakes: an owed end is not saved (%s)", exc.strerror)
                    self._unsaved.add(row_id)  # Written, then reported, by a later retry.
                    return
            await self._send(row_id)
        finally:
            self._busy.discard(row_id)
        await self.retry()

    async def _send(self, row_id: str) -> None:
        """Report one end; drop its record unless it must be tried again."""
        row = (self._rows or {}).get(row_id)
        if row is None:
            return
        try:
            await self._report(row_id, dict(row.get("outcome") or {}))
        except Fault as exc:
            if exc.code == "unavailable":
                return
        except OSError as exc:
            logger.warning("chat wakes: an end is not reported yet (%s)", exc.strerror)
            return
        try:
            await self._update(lambda rows: rows.pop(row_id, None))
        except OSError as exc:
            logger.warning("chat wakes: owed ends not saved (%s)", exc.strerror)

    async def _update(self, change: Callable[[dict[str, Any]], Any]) -> None:
        """*change* on the records as they are on disk now, written; raises ``OSError``."""
        from kiro_crew.scheduling import pending

        _answer, data = await asyncio.to_thread(pending.update, _path(), change)
        self._rows = {
            str(key): row
            for key, row in data.items()
            if isinstance(row, dict) and isinstance(row.get("outcome", {}), dict)
        }

    async def _hold(self) -> None:
        """Take this Receiver's owner lock, once. Raises ``OSError``."""
        if self._held is None:
            held = await asyncio.to_thread(_take, self._owner)
            if self._held is None:
                self._held = held
            else:
                held.close()

    def _gone(self, owner: object) -> bool:
        """Whether *owner*'s Receiver is gone: no record of an owner, or its lock can be
        taken. Blocking."""
        if owner == self._owner:
            return False
        if not isinstance(owner, str) or not owner.isalnum():
            return True
        try:
            _take(owner, create=False).close()
        except FileNotFoundError:
            return True
        except OSError:
            return False  # Held: it runs.
        return True


def _owner_of(row: dict[str, Any]) -> str:
    """The owner a record names, or "" for one that names none it could hold."""
    owner = row.get("owner")
    return owner if isinstance(owner, str) and owner.isalnum() else ""


def _owners() -> Any:
    return _path().parent / OWNERS_DIRNAME


def _take(owner: str, *, create: bool = True) -> contextlib.ExitStack:
    """Hold *owner*'s lock file until the stack closes. Raises ``BlockingIOError`` while
    another holds it. Blocking."""
    from kiro_crew import platform_compat

    folder = _owners()
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    stack = contextlib.ExitStack()
    try:
        fd = stack.enter_context(
            platform_compat.open_lock_file(folder / f"{owner}.lock", create=create)
        )
        stack.enter_context(platform_compat.file_lock(fd, exclusive=True, wait=False))
    except BaseException:
        stack.close()
        raise
    return stack


def _tidy_owners(keep: set[Any]) -> None:
    """Remove the lock files of gone owners that no record names. Blocking."""
    try:
        files = list(_owners().glob("*.lock"))
    except OSError:
        return
    for path in files:
        if path.stem in keep:
            continue
        try:
            _take(path.stem, create=False).close()
        except OSError:
            continue  # Held, or gone already.
        with contextlib.suppress(OSError):
            path.unlink()


def _path() -> Any:
    from kiro_crew.scheduling import chat_wakes

    return chat_wakes.store_dir() / FILE_NAME
