"""Whether something other than this gateway took Bots out of ``config.json``.

The gateway keeps the Bots it last knew. The config watcher shows it each version it loads,
and each save of this process shows it the version the save replaces. Bots missing there were
taken by an editor, a script or another process, and half of them or more, one of one
included, is a loss the owner is told of (``notifications/config_loss_notes.py``). What a save
of this process itself removes is never one, however many: the owner did that here.

A loss holds times, counts and version ids, never a Bot's name or a setting. The open one is
kept over a restart in a mark that every sandbox hides (``owner_marks.BOTS_MISSING``), never in
the bell log: an agent can write there, and the card would offer it as the way back.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path

from kiro_crew.config import config_history, owner_marks
from kiro_crew.config.bot_loss import Holdings, holdings

logger = logging.getLogger("kiro_crew.config.loader")


@dataclass(frozen=True)
class Loss:
    #: The version (``config_history.digest``) in effect before it, and its Bots.
    version: str
    before: int
    #: The version that first lost them: another one in effect means a later change, which
    #: going back undoes too. ``""`` when a save covered it at once.
    now_version: str
    #: The Bots that were left when it was found.
    now: int
    #: The version last seen in effect while it was open: a start on it finds nothing new.
    last_version: str
    #: When it was found: what tells one loss from the next.
    at: str


_lock = threading.Lock()
#: The Bots last known, by name, with the version that held them. ``None``: not watching.
_known: tuple[dict[str, str], str] | None = None
#: The Bots this process last saw in effect. ``None``: none seen yet, and then ``_known`` is an
#: older version's, which says what may be lost but never that anything came back.
_seen: dict[str, str] | None = None
#: From before this process watched, for :func:`started`: the newest kept version ahead of its
#: first save (a start can save an upgrade over an outside edit), and its last save.
_kept: tuple[dict[str, str], str] | None = None
_early: tuple[dict[str, str], str] | None = None
#: Saves of this process on their way to the file, and how many there have been.
_saving = 0
_saves = 0
_loss: Loss | None = None
#: A loss that could not be written down yet. It opens once it is: a card held in memory alone
#: would be gone after a restart, with nothing left to find the loss by.
_unwritten: Loss | None = None
#: ``_loss`` is over, but its record could not be removed. It stays open till that works: a
#: card closed in memory alone would come back at the next start.
_over = False
#: The version the owner chose to keep, while it is in effect.
_accepted: str | None = None
#: For **Undo**: the loss the owner put back last, the version that replaced, and the one in
#: effect since.
_undo: tuple[Loss, str, str] | None = None


def missing(before: dict[str, str], now: dict[str, str]) -> set[str]:
    """The Bots of *before* that *now* has under neither their ``member_id`` nor their name.

    One Bot of *now* stands for one of *before*: the same row first, then the ``member_id``,
    then the name. Two rows can hold one ``member_id``, when a row was copied by hand.
    """
    same = {name for name, member_id in before.items() if now.get(name) == member_id}
    left = {name: member_id for name, member_id in now.items() if name not in same}
    by_id: dict[str, list[str]] = {}
    for name, member_id in left.items():
        if member_id:
            by_id.setdefault(member_id, []).append(name)
    rest = []
    # One whose name is gone has only its ``member_id`` to be found by, so it picks first.
    for name in sorted(before.keys() - same, key=lambda name: (name in left, name)):
        if twins := by_id.get(before[name]):
            del left[twins.pop()]
        else:
            rest.append(name)
    return {name for name in rest if name not in left}


def _record(loss: Loss | None, accepted: str | None) -> bool:
    """Write down what is open or was kept; only then may memory say it. Lock held.

    With nothing to say the mark goes. False when it could not be written or removed.
    """
    if loss is None and accepted is None:
        return owner_marks.drop(owner_marks.BOTS_MISSING)
    said = {
        "loss": asdict(loss) if loss else None,
        "accepted": accepted,
        # No version is kept of "no file", so this one is then from before the deletion.
        "newest": _newest_version(),
    }
    return owner_marks.put(owner_marks.BOTS_MISSING, json.dumps(said))


def _open() -> None:
    """Open the loss that waits to be written down, if it can be now. Lock held."""
    global _loss, _unwritten, _over
    if _unwritten is not None and _record(_unwritten, _accepted):
        _loss, _unwritten, _over = _unwritten, None, False


def _close() -> None:
    """End the open loss, now or once its record can be removed. Lock held."""
    global _loss, _unwritten, _accepted, _over
    _unwritten = None
    if _record(None, None):
        _loss, _accepted, _over = None, None, False
    else:
        _over = True


def _newest_version() -> str | None:
    try:
        return next((copy.digest for copy in config_history.copies()), None)
    except OSError:
        return None


def _recorded() -> tuple[Loss | None, str | None, str | None]:
    """What :func:`_record` wrote; a mark that says something else counts as none."""
    try:
        said = json.loads(owner_marks.read(owner_marks.BOTS_MISSING) or "{}")
        accepted, row, newest = said.get("accepted"), said.get("loss"), said.get("newest")
        found = Loss(**{field.name: row[field.name] for field in fields(Loss)}) if row else None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None, None, None
    if found is not None and not (
        all(
            type(each) is str
            for each in (found.version, found.now_version, found.last_version, found.at)
        )
        and type(found.before) is int
        and type(found.now) is int
    ):
        found = None
    return (
        found,
        accepted if isinstance(accepted, str) else None,
        newest if isinstance(newest, str) else None,
    )


def _moved_on(version: str) -> None:
    """*version* is in effect now: an open loss notes it, and another kept one is forgotten.

    Call with the lock held.
    """
    global _loss, _unwritten, _accepted
    if _unwritten is not None:
        _unwritten = replace(_unwritten, last_version=version)
    loss = replace(_loss, last_version=version) if _loss else None
    accepted = _accepted if _accepted == version else None
    if (loss, accepted) != (_loss, _accepted) and _record(loss, accepted):
        _loss, _accepted = loss, accepted


def _look(now: dict[str, str], version: str) -> bool:
    """Whether Bots were lost between the ones last known and *now*. Call with the lock held."""
    global _unwritten
    if _known is None:
        return False
    if _seen is None and version and version in (_accepted, _loss and _loss.last_version):
        return False  # The owner was told of this version, or kept it, before the restart.
    before, before_version = _known
    lost = missing(before, now)
    if not lost or 2 * len(lost) < len(before):
        return False
    first = _unwritten or (None if _over else _loss)
    _unwritten = Loss(
        # A second loss before the owner has answered: the way back is still the version
        # from before the first, and it undoes all that changed since the first.
        version=first.version if first else before_version,
        before=first.before if first else len(before),
        now_version=first.now_version if first else version,
        now=len(now),
        last_version=version,
        at=datetime.now(timezone.utc).isoformat(),
    )
    _open()
    return True


def seen() -> int:
    """A mark to take before a load, for :func:`loaded`."""
    return _saves


def _bots_of(document: dict) -> tuple[dict[str, str], str]:
    return holdings(document)[0], config_history.digest(document)


def _bots_in(content: bytes | None) -> tuple[dict[str, str], str] | None:
    """The Bots of a file's *content* and its version; ``None`` when it cannot be told."""
    try:
        document = {} if content is None else config_history.parse(content)
        return None if document is None else _bots_of(document)
    except Exception:  # noqa: BLE001 - a note about lost Bots must not stop the watcher
        logger.debug("bots missing: a version could not be read", exc_info=True)
        return None


def _newest_kept() -> tuple[dict[str, str], str] | None:
    try:
        newest = config_history.copies()[:1]
        kept = config_history.read(newest[0]) if newest else None
        return _bots_of(kept) if kept is not None else None
    except Exception:  # noqa: BLE001 - a note about lost Bots must stop neither save nor watcher
        logger.debug("bots missing: no kept version to compare with", exc_info=True)
        return None


def _load_again() -> None:
    """Have the watcher look once more: a load beside the save said nothing."""
    from kiro_crew.config import live  # lazy: a process that only saves never needs it

    live.reread_on_next_tick()


def loaded(content: bytes | None, mark: int) -> None:
    """The watcher loaded *content*; ``None`` when there is no ``config.json``.

    A load that a save of this process ran beside may hold the version from before it, so
    it says nothing: the end of the save asks the watcher for another. Nor does a file that
    does not parse.
    """
    global _known, _seen
    if (now := _bots_in(content)) is None:
        return
    bots, version = now
    with _lock:
        if _known is None or _saving or mark != _saves:
            return
        _look(bots, version)
        _known, _seen = (bots, version), bots
        _moved_on(version)


def started(content: bytes | None, *, readable: bool = True) -> None:
    """Begin with the version the gateway started on, before the history keeps it.

    One that is not *readable*, or does not parse, says nothing: the first load that does is
    compared instead. A save by any Kiro Crew process is the newest kept version, unless its
    copy could not be written. So when the newest says something else, most likely another
    program wrote the file while the gateway was not running. A save of this process since
    then is the owner's, and is what is known from here on. After a deletion the owner was told
    of or kept, a newest version from before it is not compared with. What the owner kept
    counts only while the newest version is still the one it was kept over: once another
    version is saved, the same file is a loss of what that one held. Blocks on the disk.
    """
    global _known, _seen, _loss, _accepted
    now = _bots_in(content) if readable else None
    before = _kept or _newest_kept()
    found, accepted, newest = _recorded()
    outdated = accepted is not None and before is not None and before[1] != newest
    if (found.last_version if found else accepted) == config_history.digest({}):
        if before is not None and before[1] == newest:
            before = None
    with _lock:
        if _known is not None:
            return
        _loss, _accepted = found, accepted
        if outdated:
            _accepted = None
            _record(found, None)
        _known = before or ({}, "")
        if now is not None:
            _look(*now)
            _known, _seen = now, now[0]
            _moved_on(now[1])
        if _early is not None:
            _known, _seen = _early, _early[0]


@contextlib.contextmanager
def own_save(prior: Holdings | None, document: dict) -> Iterator[None]:
    """A write of *document* by this process over a version that holds *prior*.

    *prior* is ``None`` for an owner's write over a file that was not read.
    """
    global _known, _seen, _kept, _early, _saving, _saves
    try:
        mine = _bots_of(document)
    except Exception:  # noqa: BLE001 - a note about lost Bots must not fail a save
        logger.debug("bots missing: a save could not be read", exc_info=True)
        mine = None
    # Once, and before the save itself is kept.
    kept = _newest_kept() if _known is None and _saves == 0 else None
    with _lock:
        _kept = _kept or kept
        if prior is not None and _look(prior[0], ""):
            # Found now. Should this save fail, the next load must not find it again.
            _known, _seen = (prior[0], ""), prior[0]
        _saving += 1
        _saves += 1
    landed = False
    try:
        yield
        landed = True
    finally:
        with _lock:
            _saving -= 1
            _saves += 1
            if landed and mine is not None:
                if _known is None:
                    _early = mine
                else:
                    _known, _seen = mine, mine[0]
                _moved_on(mine[1])
        if not landed:
            _load_again()


@contextlib.contextmanager
def owner_replaces() -> Iterator[None]:
    """The owner replaces the file whole, past the config writer (a **Replace** import).

    One that raises left the settings as they were, so what is known and an open loss stay.
    """
    global _known, _seen, _saving, _saves
    with _lock:
        _saving += 1
    landed = False
    try:
        yield
        landed = True
    finally:
        with _lock:
            _saving -= 1
            _saves += 1
            if landed and _known is not None:
                # Unknown until the next load, which then has nothing to compare with.
                _known, _seen = ({}, ""), None
                _close()
        _load_again()


def owner_restored(installed: Path) -> None:
    """A **Replace** by the owner, in any process, put a copy of *installed* in place.

    It went past the config writer, so it is kept as a version here: the next start then
    compares with it, not with the settings the owner replaced. A loss told before it ends.
    Read from the backup's own file: the live one may have changed since.
    """
    from kiro_crew.config.config_history_writes import keep_version

    try:
        content = installed.read_bytes()
    except OSError:
        logger.debug("bots missing: the restored settings could not be read", exc_info=True)
        return
    if keep_version(content, landed=True):
        owner_marks.drop(owner_marks.BOTS_MISSING)


def loss() -> Loss | None:
    """The loss the owner has not answered, or ``None``."""
    return _loss


def answered(at: str) -> bool:
    """End the loss found *at*, as its Bots are back; False when that is not the open one."""
    with _lock:
        if _loss is None or _loss.at != at:
            return False
        _close()
        return True


def keep(at: str, version: str) -> bool:
    """The owner keeps *version*, the settings in effect, for the loss found *at*.

    False when that is not the open one. Raises ``OSError``, with the loss still open, when
    the answer could not be written down: the next start would ask again.
    """
    global _loss, _unwritten, _accepted, _over
    with _lock:
        if _loss is None or _loss.at != at:
            return False
        if not _record(None, version):
            raise OSError("the answer could not be written down")
        _loss, _unwritten, _accepted, _over = None, None, version, False
        return True


def put_back(found: Loss, replaced: str | None, now: str) -> bool:
    """The owner put the earlier settings back for *found*: version *now* is in effect.

    *replaced* is the version that was, ``None`` when none was. True when it was kept and
    the config writer takes it, so that it can be brought back. Blocks on the disk.
    """
    from kiro_crew.config.loader import config_path
    from kiro_crew.config.loader_document import content_refusal

    global _undo
    held = kept_version(replaced) if replaced is not None else None
    kept = held is not None and content_refusal(held[1], config_path()) is None
    with _lock:
        _undo = (found, replaced, now) if kept and replaced is not None else None
    answered(found.at)
    return kept


def undoable(at: str) -> tuple[Loss, str, str] | None:
    """The loss found *at*, the version putting back replaced and the one it made, if last."""
    last = _undo
    return last if last is not None and last[0].at == at else None


def undone(at: str) -> None:
    """The settings from before the put back are in effect again, so the loss is open again."""
    global _unwritten, _undo, _over
    with _lock:
        if _undo is not None and _undo[0].at == at:
            _unwritten, _undo, _over = _undo[0], None, False
            _open()


def end_if_back() -> None:
    """End the loss once most of its Bots are seen again. Blocks on the disk.

    First writes down what could not be written before: the heartbeat comes by here.
    """
    with _lock:
        _open()
        if _over and _unwritten is None:
            _close()
        if _seen is not None and _known is not None and _known[1]:
            _moved_on(_known[1])
        current, now = _loss, _seen
    if current is None or now is None:
        return
    kept = kept_version(current.version)
    if kept is None:
        return
    before = holdings(kept[1])[0]
    if 2 * len(missing(before, now)) < len(before):
        answered(current.at)


def kept_version(version: str) -> tuple[config_history.Copy, dict] | None:
    """The newest kept copy of *version* with its settings; ``None`` when it cannot be read."""
    try:
        for copy in config_history.copies():
            if copy.digest == version and (held := config_history.read(copy)) is not None:
                return copy, held
    except OSError:
        pass
    return None
