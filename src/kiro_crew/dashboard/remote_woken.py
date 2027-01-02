"""The Bots a remote owner credential woke: what they may not start, and how their work ends.

The credential (:mod:`crew_api_owner_remote`) works for a program on another machine, so
what it starts must end with it. One record per Bot, from the credential's first wake of
that Bot until its end has been applied:

* **While it stands** (:func:`limited`) the Bot's chat, every worker of the Bot and every
  sub-agent of these start nothing that the end would not stop. Only a turn that the owner
  typed in the Bot's own chat is free of it.
* **Once the credential ends** (:func:`grant_ended`, or its time is over) the Bot is paused as
  its profile's Pause does it, and what that Pause lets go on is stopped too. Of what waits
  there, and of the stopped turns, only what the owner typed is kept (:mod:`remote_ended`).
  Until nothing of the work is left the owner can let nothing of the Bot go on
  (:func:`ending`), and then only after :func:`clear`.

The end goes through the stages :data:`ENDED`, :data:`PAUSED_BOT` and :data:`CLEANED`, and the
record goes once the chat names what was dropped. Each stage is written before the next begins,
and can be done again: a dropped piece is counted, by its identity, on disk before it is stopped
or taken away, and each notice carries the end's id.

The record is a file no sandboxed session can read or write (``member_records``), so a restart
keeps it. While it cannot be read every Bot counts as limited and none can be woken.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, Final

from kiro_crew import crew_mode, crew_pause, member_records
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.dashboard import remote_ended

logger = logging.getLogger(__name__)

KIND: Final = "remote-woken"
#: More than every Bot of a gateway needs; a bigger file is not one this module wrote.
_MAX_BYTES: Final = 8 * 1024 * 1024
#: The stages of a record. With the last one nothing of the work is left, on disk either.
WOKEN, ENDED, PAUSED_BOT, CLEANED = "woken", "ended", "paused", "cleaned"
#: Why a credential ended, for the notices. ``""``: nobody can say which.
REVOKED, PAUSED, EXPIRED = "revoked", "paused", "expired"
#: The first and the longest wait before what is left is stopped again.
RETRY_SECS = 1.0
RETRY_MAX_SECS = 30.0
#: The longest sleep before the ends are read again: in use, and while saved chats are put back.
LOOK_SECS = 60.0
RESTORE_LOOK_SECS = 0.2
#: How long the resume after a restart waits for the first look at the record.
START_WAIT_SECS = 20.0

_Row = dict[str, Any]
#: Held for a read or a write of the file, and never on the event loop.
_file_lock = threading.Lock()
#: Held to publish a change of :data:`_woken` alone.
_lock = threading.Lock()
#: ``{the Bot's chat: row}``, replaced and never edited, so the event loop reads it without the
#: lock. ``None`` until the file was read. A row: ``was`` (the chats the Bot had before), ``grant``,
#: ``name`` (the credential's, read while it worked), ``stage``, ``why``, ``end`` (the id its
#: notices carry), ``kept`` (the waiting messages the owner typed, ``remote_ended.at_end``),
#: ``done`` (the identities of the dropped pieces) and ``items`` (what the notice names of them).
_woken: dict[str, _Row] | None = None
#: What the file holds. Only an end is published before it is written.
_saved: dict[str, _Row] | None = None
#: How often this process was told that a credential ended, by its id.
_told: dict[str, int] = {}


class Unreadable(OSError):
    """The record cannot be read, so nobody can say which Bots are limited."""


# ── the record ───────────────────────────────────────────────────────────────


def _path() -> Path:
    return member_records.records_dir(KIND) / "state.json"


def _read_row(row: _Row) -> _Row:
    if row["stage"] not in (WOKEN, ENDED, PAUSED_BOT, CLEANED):
        raise ValueError("unknown stage")
    return {
        **{field: str(row[field]) for field in ("grant", "name", "stage", "why", "end")},
        **{field: [str(one) for one in row[field]] for field in ("was", "kept", "done")},
        "items": [{k: str(one[k]) for k in ("kind", "text")} for one in row["items"]],
    }


def load() -> None:
    """Read the record once. BLOCKING. Raises :class:`Unreadable`."""
    global _woken, _saved
    with _file_lock:
        if _woken is not None:
            return
        try:
            rows = json.loads(read_bytes_with_retry(_path(), max_bytes=_MAX_BYTES))
            read = {str(key): _read_row(row) for key, row in rows.items()}
        except FileNotFoundError:
            read = {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise Unreadable("the record of woken Bots cannot be read") from exc
        with _lock:
            _saved = read
            # An end that was told before the file could be read counts.
            _woken = {k: _end_of(r, "") if r["grant"] in _told else r for k, r in read.items()}


def _write(rows: dict[str, _Row]) -> None:
    """Put *rows* in the file. BLOCKING, under :data:`_file_lock`."""
    global _saved
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(rows), mode=0o600, restrict_to_owner=True, fsync=True)
    _saved = rows


def _row(root: str) -> _Row | None:
    return (_woken or {}).get(root)


def _change(root: str, change: Callable[[_Row], _Row | None]) -> None:
    """Write what *change* makes of the row of *root*, ``None`` to drop it, then publish it. A
    write that fails raises and changes nothing. BLOCKING."""
    global _woken
    with _file_lock:
        new = change((_woken or {})[root])

        def rows() -> dict[str, _Row]:
            rest = {key: kept for key, kept in (_woken or {}).items() if key != root}
            return rest if new is None else {**rest, root: new}

        _write(rows())
        with _lock:
            _woken = rows()


def _write_ends() -> bool:
    """Write the ends that are in memory alone. ``False`` when the disk refuses. BLOCKING."""
    with _file_lock:
        try:
            if _woken is not None and _woken != _saved:
                _write(_woken)
        except OSError:
            logger.warning("the end of a remote credential is not on disk yet", exc_info=True)
            return False
    return True


def _read(grant: str) -> _Row:
    """Credential *grant* as the owner's list shows it, also once it expired. Empty when it is
    not there. Raises when it cannot be read. BLOCKING."""
    from kiro_crew.dashboard import local_authorization as la

    rows = la.gateway_local_authorization().grants(renewable=True)
    return next((row for row in rows if row["grant_id"] == grant), {})


def _view(grant: str) -> _Row:
    """:func:`_read` for a notice, which says less when it cannot be read."""
    try:
        return _read(grant)
    except Exception:  # noqa: BLE001
        logger.warning("could not read a remote credential for its notice", exc_info=True)
        return {}


def _why(seen: _Row) -> str:
    """Why the credential of the record *seen* does not work now, as far as that says."""
    if seen.get("pause"):
        return PAUSED
    return EXPIRED if 0 < seen.get("expires_at", 0) <= time.time() else ""


def _add(root: str, old: _Row | None, grant: str, told: int) -> bool:
    """Store a row of *grant* for *root*, then publish it. ``False`` when the credential ended or
    the row *old* changed meanwhile: then nothing is added. BLOCKING."""
    global _woken
    from kiro_crew.member_goals import scrub_text

    name = scrub_text(_view(grant).get("client_name") or grant)  # for the notices
    new: _Row = {"grant": grant, "name": name, "stage": WOKEN, "why": ""}
    new |= {"end": uuid.uuid4().hex, "was": (old or {}).get("was", [])}
    new |= {"kept": [], "done": [], "items": []}
    with _file_lock:
        _write({**(_woken or {}), root: new})
        with _lock:
            rows = _woken or {}
            if ends_told(grant) == told and rows.get(root) in (old, new):
                _woken = {**rows, root: new}
                return True
        _write(_woken or {})
    return False


def ends_told(grant: str) -> int:
    """How often credential *grant* ended in this process. Read before it is asked what the
    credential may do, and given to :func:`mark`."""
    return _told.get(grant, 0)


async def mark(state: Any, root: str, grant: str, told: int) -> bool:
    """Put the Bot chat *root* under credential *grant*, before its wake runs. ``False``: the
    credential ended since *told* was read (:func:`ends_told`), or an end is still being applied
    there, so nothing may start yet. Raises when it is not stored."""
    await asyncio.to_thread(load)
    root = _root_of(root) or root
    row = _row(root)
    if ends_told(grant) != told or ending(root):
        return False
    if row is None or row["grant"] != grant:
        if not await asyncio.to_thread(_add, root, row, grant, told):
            return False
    _watch(state).standing.add(grant)  # the caller just asked it
    _watch(state).look.set()
    return True


def moved(old: str, new: str) -> None:
    """The Bot of chat *old* gets the chat *new*: its record names both from now on. Asked before
    anything else says so. Raises while an end is applied. BLOCKING."""
    global _woken
    if old == new:
        return
    load()
    with _file_lock:
        if (root := _root_of(old)) is None or root == new:
            return
        if ending(root):
            raise OSError("the work of the Bot is being stopped; the next open of it moves it")

        def rows() -> dict[str, _Row]:
            rest = dict(_woken or {})
            row = rest.pop(root)
            return {**rest, new: {**row, "was": [*(k for k in row["was"] if k != new), root]}}

        _write(rows())
        with _lock:
            _woken = rows()


async def retire(state: Any, key: str) -> bool:
    """Before another Bot takes the chat key *key* of a deleted one: forget that one's record.
    ``False`` while its work runs, will go on by itself or is being stopped. Raises when unknown."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for
    from kiro_crew.dashboard.crew_pause_jobs import any_job_runs
    from kiro_crew.dashboard.handlers.crew_workers import bot_sessions
    from kiro_crew.dashboard.restart_resume import resume_comes_first
    from kiro_crew.subagent_manager import spawn_tree

    await asyncio.to_thread(load)
    if (root := _root_of(key)) is None:
        return True
    # With the record goes the limit on the workers of every chat that Bot had.
    keys = await (_sessions(state, root) if root == key else bot_sessions(state, key))
    manager = getattr(state, "subagents", None)
    for one in keys if manager is not None else ():
        linked = getattr(state.get_slot(one), "linked_session_key", "") or ""
        if await spawn_tree.tree_at_work(manager, session_key_for(one, linked)):
            return False
    slots = [slot for one in keys if (slot := state.get_slot(one)) is not None]
    if ending(root) or any(resume_comes_first(state, one) for one in keys):
        return False
    if any(
        s.running or s.linked_turn_running or any_job_runs(state, s) or remote_ended.runs_later(s)
        for s in slots
    ):
        return False
    await asyncio.to_thread(
        _change,
        root,
        lambda row: {**row, "was": [k for k in row["was"] if k != key]} if root != key else None,
    )
    return True


# ── the limit ────────────────────────────────────────────────────────────────


def owner_typed(slot: Any) -> bool:
    """Whether the owner started *slot*'s running turn by a message, and no other text got in."""
    typed = getattr(slot, "_turn_owner_sent", False) is True
    return typed and getattr(slot, "_turn_foreign_steered", False) is not True


def _chat_of(state: Any, session_key: str) -> tuple[str, bool]:
    """The slot key of the chat *session_key* works for, and whether it is that chat's own
    session and no sub-agent's. ``""`` when it cannot be told."""
    from kiro_crew.dashboard.session_control import caller_slot_key

    if not session_key.startswith("subagent:"):
        return caller_slot_key(state, session_key) or session_key.removeprefix("dashboard:"), True
    from kiro_crew.subagent_manager import spawn_tree

    manager = getattr(state, "subagents", None)
    root = spawn_tree.root_of_session(manager, session_key) if manager is not None else ""
    return (caller_slot_key(state, root) or root.removeprefix("dashboard:"), False)


def _root_of(key: str) -> str | None:
    """The chat whose record names *key* as the Bot's chat, now or before."""
    rows = _woken or {}
    return next((root for root, row in rows.items() if key == root or key in row["was"]), None)


def _bot_over(state: Any, chat: str, *, woken: bool = True) -> str:
    """The Bot's chat that *chat* is or works for, or ``""``. With *woken*, only a Bot that a
    credential woke; any Bot while the record is not read."""
    key, seen = chat, set[str]()
    while key and key not in seen:
        slot = state.get_slot(key)
        if woken and _woken is not None:
            found = _root_of(key) is not None
        else:
            found = slot is not None and crew_mode.slot_is_mate_thread(slot)
        if found:
            return key
        seen.add(key)
        key = crew_mode.holder_of(slot, key)
    return ""


def limited(state: Any, session_key: str) -> bool:
    """Whether the session *session_key* may start only what the end of a credential stops.
    Memory only. A sub-agent nobody can place is limited while any Bot is."""
    if _woken == {} or not session_key:
        return False
    chat, own = _chat_of(state, session_key)
    if not chat:
        return True
    bot = _bot_over(state, chat)
    return bool(bot) and not (own and bot == chat and owner_typed(state.get_slot(chat)))


def under_a_bot(state: Any, session_key: str) -> bool:
    """Whether *session_key* is or works for any Bot, or nobody can say. Memory only."""
    chat, _own = _chat_of(state, session_key)
    return not chat or bool(_bot_over(state, chat, woken=False))


# ── the end ──────────────────────────────────────────────────────────────────


class _Watch:
    """The one task that waits for ends, and a task for each Bot whose end is applied."""

    def __init__(self) -> None:
        self.look = asyncio.Event()
        self.ending: dict[str, asyncio.Task[None]] = {}
        #: The sub-agents each of these tasks stops, by the chat they work for.
        self.trees: dict[str, dict[str, Any]] = {}
        #: The credentials that the last look saw working.
        self.standing: set[str] = set()
        #: The first look is over, whatever it found.
        self.looked = asyncio.Event()
        #: The chats whose wakes wait until their credential is known to work.
        self.wakes: set[str] = set()


def _watch(state: Any) -> _Watch:
    watch = getattr(state, "_remote_woken_watch", None)
    if not isinstance(watch, _Watch):
        watch = state._remote_woken_watch = _Watch()
    return watch


def _keep(state: Any, task: asyncio.Task[None]) -> asyncio.Task[None]:
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return task


def start(state: Any) -> None:
    """Start the watch, with the gateway: an end that passed while it was down counts too."""
    _watch(state)  # from now on :func:`holds_wake` answers
    _keep(state, asyncio.create_task(_run(state), name="remote-woken-bots"))


def _end_of(row: _Row, why: str) -> _Row:
    return {**row, "stage": ENDED, "why": why} if row["stage"] == WOKEN else row


def _tell(grant: str, why: str) -> None:
    global _woken
    with _lock:
        _told[grant] = ends_told(grant) + 1
        for key, row in (_woken or {}).items():
            if row["grant"] == grant:
                _woken = {**(_woken or {}), key: _end_of(row, why)}


def grant_ended(state: Any, grant: str, why: str = "") -> None:
    """Credential *grant* was revoked or paused, and *why* when the caller knows: its Bots stop.
    The watch writes it down; until then :func:`keep_end` lets nobody give the credential back."""
    _tell(grant, why)
    _watch(state).look.set()


def keep_end(grant: str, seen: _Row | None = None) -> None:
    """Before the owner resumes or renews credential *grant*: an end of it that its Bots still
    have to take is on disk, else this raises. Nothing tells of it afterwards. *seen*: its record,
    from a caller that holds the record's lock. BLOCKING."""
    from kiro_crew.dashboard import local_authorization as la

    seen = _read(grant) if seen is None else seen
    if seen.get("kind") != la.KIND_OWNER_REMOTE:
        return
    load()
    if why := _why(seen):
        _tell(grant, why)
    if not _write_ends():
        raise OSError("the end of the credential cannot be stored")


def ending(root: str) -> bool:
    """Whether the end of a credential is being applied to the Bot of chat *root*, so the owner
    cannot resume it. While the record cannot be read, a pause for an end may be one of these."""
    if _woken is None:
        return bool((crew_pause.record(root) or {}).get("owner_only"))
    row = _row(_root_of(root) or "")
    return row is not None and row["stage"] != WOKEN


def ending_over(state: Any, key: str) -> bool:
    """:func:`ending` for the Bot that the chat *key* works for, its pause written or not."""
    return any(ending(root) for root in {*crew_pause.roots_naming(key), _bot_over(state, key)})


async def clear(state: Any, root: str, worker: str = "") -> bool:
    """Before the pause for an end lets the Bot of chat *root* go, or *worker* alone: drop what
    came in since, but for what the owner typed, and say so. ``False``: it is not off the disk, so
    nothing may go on yet. With ``True`` no await followed the last look, which found nothing."""
    from kiro_crew.dashboard.handlers.crew_pause import say_dropped

    pause = crew_pause.record(root) or {}
    chats = [] if worker or pause.get("root_released") else [root]
    keys = {worker} if worker else {*chats, *pause.get("held", ())}
    if not remote_ended.loaded(state):
        return False
    await remote_ended.read_rows(state, keys)
    stored = False
    while (late := remote_ended.drop_rest(state, chats, keys, ())) or not stored:
        try:
            stored = await remote_ended.saved(state, keys)
        finally:  # a caller that is cancelled says it too
            await say_dropped(state, root, len(late), remote_ended.listed(late), None)
        if not stored:
            return False
    return True


async def first_look(state: Any) -> None:
    """Wait, for a bounded time, until the record and its credentials were asked once:
    :func:`unsettled` then says which chats a restart's resume leaves out."""
    try:
        await asyncio.to_thread(load)
        if _woken:
            await asyncio.wait_for(_watch(state).looked.wait(), START_WAIT_SECS)
    except (TimeoutError, Unreadable):
        logger.warning("the remote credentials were not read in time: their Bots wait")


def unsettled(state: Any, name: str) -> bool:
    """Whether nobody can say yet that the work of chat *name* may go on after a restart: it is or
    works for a Bot whose credential is not known to work, and that is not paused for its end."""
    if _woken == {} or not (key := _bot_over(state, name)):
        return False
    row = _row(_root_of(key) or "")
    if row is None:
        return True
    if row["stage"] == WOKEN:
        return row["grant"] not in _watch(state).standing
    return row["stage"] == ENDED


def holds_wake(state: Any, key: str) -> bool:
    """Whether what waits for the Bot's chat *key* may start no turn yet, as :func:`unsettled`
    says. The watch asks for its turn once it may."""
    watch = getattr(state, "_remote_woken_watch", None)
    if not isinstance(watch, _Watch) or not unsettled(state, key):
        return False
    watch.wakes.add(key)
    return True


async def _run(state: Any) -> None:
    from kiro_crew.dashboard import mate_thread_wakes

    watch = _watch(state)
    while True:
        watch.look.clear()
        try:
            wait = await _look(state, watch)
        except Exception:  # noqa: BLE001 - asked again: an end must not be lost
            logger.warning("could not look for ended remote credentials", exc_info=True)
            wait = RETRY_MAX_SECS
        watch.looked.set()
        for key in [key for key in watch.wakes if not unsettled(state, key)]:
            watch.wakes.discard(key)
            mate_thread_wakes.schedule_flush(state, key)
        with suppress(TimeoutError):
            await asyncio.wait_for(watch.look.wait(), wait)


def _ends_at(grant: str) -> float:
    from kiro_crew.dashboard import local_authorization as la

    return la.gateway_local_authorization().ends_at(grant)


async def _look(state: Any, watch: _Watch) -> float | None:
    """Apply each end that is due; how long until the next look, ``None`` with no record. An end
    is written at once, and applied once the restore has put the saved chats back and the turns a
    restart cut are known: a pause before that would hold none of the Bot's workers."""
    from kiro_crew.dashboard import owed_tabs, restart_resume

    await asyncio.to_thread(load)
    restored = owed_tabs.over(state) and restart_resume.cut_known(state)
    wait = LOOK_SECS if restored else RESTORE_LOOK_SECS
    for root, row in list((_woken or {}).items()):
        if row["stage"] == WOKEN:
            try:
                ends = await asyncio.to_thread(_ends_at, row["grant"])
            except Exception:  # noqa: BLE001 - the record of grants: not known to have ended
                logger.warning("could not read when a remote credential ends", exc_info=True)
                watch.standing.discard(row["grant"])
                wait = min(wait, RETRY_MAX_SECS)
                continue
            if (left := ends - time.time()) > 0:
                watch.standing.add(row["grant"])
                wait = min(wait, left)
                continue
            _tell(row["grant"], _why(await asyncio.to_thread(_view, row["grant"])))
        if restored and root not in watch.ending:
            watch.ending[root] = task = _keep(state, asyncio.create_task(_end(state, root)))
            task.add_done_callback(partial(_over, watch, root))
    if not await asyncio.to_thread(_write_ends):
        wait = min(wait, RETRY_SECS)
    return wait if _woken else None


def _over(watch: _Watch, root: str, _task: Any) -> None:
    watch.ending.pop(root, None)
    watch.look.set()


def _chats(root: str) -> list[str]:
    """The chats of the Bot of chat *root*: this one and those it had before."""
    return [root, *(_row(root) or {}).get("was", ())]


async def _sessions(state: Any, root: str) -> list[str]:
    """The slot keys of the Bot's chats and of their workers."""
    from kiro_crew.dashboard.handlers.crew_workers import bot_sessions

    lists = [await bot_sessions(state, chat) for chat in _chats(root)]
    return list(dict.fromkeys(key for keys in lists for key in keys))


async def _count(root: str, gone: list[remote_ended.Dropped], **fields: Any) -> None:
    """Before the pieces *gone* go: write those the record does not name yet, and *fields*."""

    def change(row: _Row) -> _Row:
        new = {one.ident: one for one in gone if one.ident not in row["done"]}
        items = remote_ended.listed([*new.values()], len(row["items"]))
        return {**row, **fields, "done": [*row["done"], *new], "items": [*row["items"], *items]}

    await asyncio.to_thread(_change, root, change)


async def _let_go(state: Any, root: str, keys: list[str]) -> None:
    """Count the turns of *keys* that a restart cut and its resume still holds, and take them from
    it: it could start one after the owner's Resume."""
    from kiro_crew.dashboard.restart_resume import let_go, still_to_resume

    if cut := [k for k in keys if k in still_to_resume(state) and not crew_pause.owes(k)]:
        await _count(root, [await remote_ended.turn_of(state, _chats(root), key) for key in cut])
        let_go(state, cut)


async def _end(state: Any, root: str) -> None:
    """Take the Bot of chat *root* from stage to stage until its record is gone: each pass does
    what the record's stage asks for, again when it failed."""
    from kiro_crew.dashboard.handlers.crew_pause import pause_for_ended_credential, say_dropped

    wait, quiet = RETRY_SECS, False
    try:
        while (row := _row(root)) is not None and row["stage"] != WOKEN:
            try:
                if not await crew_pause.ensure_loaded():
                    raise OSError("the pause file cannot be read")  # no pause is no news then
                cause = {"credential": row["name"], "why": row["why"], "end": row["end"]}
                keys = await _sessions(state, root)
                await _let_go(state, root, keys)
                row = (_woken or {})[root]  # with what was just counted
                if row["stage"] == ENDED:
                    if not (crew_pause.record(root) or {}).get("owner_only"):
                        # Once it is paused, what a restart put back can be from that time.
                        kept, void = remote_ended.at_end(state, keys, row["kept"])
                        await _count(root, void, kept=kept)
                    count = partial(_count, root)
                    await pause_for_ended_credential(state, root, _chats(root), cause, count)
                    await _count(root, [], stage=PAUSED_BOT)
                elif row["stage"] == CLEANED:
                    await say_dropped(state, root, len(row["done"]), row["items"], cause)
                    await asyncio.to_thread(_change, root, lambda _row: None)
                elif crew_pause.root_paused(root) and not await _nothing_left(state, root):
                    quiet = False
                    await asyncio.sleep(wait)
                    wait = min(wait * 2, RETRY_MAX_SECS)
                elif crew_pause.root_paused(root) and not quiet:
                    quiet = True  # once more: a turn that just ended can still hand in its report
                    await asyncio.sleep(RETRY_SECS)
                else:  # or the Bot was deleted
                    await _count(root, [], stage=CLEANED)
            except Exception:  # noqa: BLE001 - tried again for as long as it takes
                logger.warning("the end of a remote grant is not done in %s", root, exc_info=True)
                await asyncio.sleep(wait)
                wait = min(wait * 2, RETRY_MAX_SECS)
    finally:
        for tree in _watch(state).trees.pop(root, {}).values():
            tree.close()
    logger.info("the end of a remote grant was applied to %s", root)


async def _nothing_left(state: Any, root: str) -> bool:
    """One pass over the chats of the Bot and their workers; ``True`` when it found nothing at
    work and nothing that waits but what the owner typed, and what went is off the disk. The Bot
    can be deleted during it, so each stop asks whether it is still paused."""
    from kiro_crew.dashboard import crew_pause_jobs
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn
    from kiro_crew.dashboard.chat_utils_slots import session_key_for
    from kiro_crew.dashboard.crew_api_approvals import stop_turn_refusing_its_approvals
    from kiro_crew.subagent_manager import spawn_tree

    held = partial(crew_pause.root_paused, root)
    left = False
    for key in await _sessions(state, root):
        slot = state.get_slot(key)
        linked = getattr(slot, "linked_session_key", "") or ""
        if slot is not None and (slot.running or slot.linked_turn_running):
            left = True
            if held() and not crew_pause.stop_pressed(slot) and not crew_pause.owes(key):
                await _count(root, [await remote_ended.turn_of(state, _chats(root), key)])
                crew_pause.note_stop(slot)  # the pause let it go on, so no Resume continues it
            stop = partial(stop_slot_turn, state, slot, source="crew_api", escalate=False)
            await stop_turn_refusing_its_approvals(state, None, key, stop, still=held)
        if held() and slot is not None and await crew_pause_jobs.stop_every_job(state, slot):
            left = True
        if held() and (manager := getattr(state, "subagents", None)) is not None:
            trees = _watch(state).trees.setdefault(root, {})
            if key not in trees:
                trees[key] = spawn_tree.TreeStop(manager, session_key_for(key, linked))
            left = not await trees[key].look() or left
    if held() and not (remote_ended.loaded(state) and await _nothing_waits(state, root)):
        left = True
    return held() and not left


async def _nothing_waits(state: Any, root: str) -> bool:
    """Drop what waits in the chats of the Bot and their workers, except what the owner typed.
    ``True`` when nothing did, and no restart brings any of it back."""
    keys = await _sessions(state, root)
    await remote_ended.read_rows(state, keys)
    while (row := _row(root)) is not None and crew_pause.root_paused(root):
        done = {*row["done"]}
        waiting = remote_ended.waiting(state, _chats(root), keys, done)
        if {one.ident for one in waiting} <= done:
            # No await since it was read: only what is counted goes.
            remote_ended.drop_rest(state, _chats(root), keys, done, row["kept"])
            return await remote_ended.saved(state, keys) and not waiting
        await _count(root, waiting)
    return True
