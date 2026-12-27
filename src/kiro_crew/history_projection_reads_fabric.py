"""The tab-id index kept in place: Runtime Fabric only.

With the fabric off every write that names a tab id drops the transcript tab-id index
and the next chained read rebuilds it, as on main. With it on, a write that only
ADDS a key to a chain (a new transcript, a key's first tab id, a save naming a tab
id the index lacks a file for) joins the built index in place, and a tab id that did
not change keeps it. Only the seams in ``history``, ``history_projection`` and ``history_append`` call here, each after reading the switch.

The gateway's one log (``DashboardState.conversation_log``) writes every tab id, and an
existing file's first one is minted at that write, so a file the index covers holds no
tab id it lacks. Only a file put in the directory by something else can, and
:func:`_only_new_file` sends that to a rebuild.

The set of transcript names the built index covers rides on the log as
``_tab_index_names`` (``None`` until a fabric rebuild read every one of them), under the log's
lock.
"""

from __future__ import annotations

import fnmatch
import os
from typing import TYPE_CHECKING, Any

from kiro_crew.history_rewrite import _history_facade, rewrite_metadata_line

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_projection import SessionMetadataProjection, TranscriptReadProjection

_NAMES = "_tab_index_names"


def _facade() -> Any:
    return _history_facade()


def _index_key_filename(key: str) -> str:
    """The filename the rebuild sorts an index key by (the inverse of ``_index_key_for_stem``)."""
    return key.replace(":", "_", 1) + ".jsonl"


def warm_tab_id_index(proj: "TranscriptReadProjection") -> None:
    """Build the index now if it is not built (``maintenance._kick_tab_index_warm``)."""
    with proj._log._lock:
        if proj._log._tab_id_index is None:
            proj._log._rebuild_tab_id_index()


def rebuild_tab_id_index(proj: "TranscriptReadProjection") -> None:
    """Main's rebuild, recording the names whose tab id (or none) it read, or None when it
    could not read one of them: no write then keeps or amends the index in place. Under the owner lock.
    """
    log = proj._log
    facade = _facade()
    index: dict[str, list[str]] = {}
    names: set[str] = set()
    unread = False
    for path in sorted(log._dir.glob(facade._TAB_ID_INDEX_GLOB)):
        key = facade._index_key_for_stem(path.stem)
        try:
            stat = path.stat()
        except OSError:
            unread = True
            continue
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        cached = log._tab_id_by_key.get(key)
        if cached is not None and cached[0] == stamp:
            tab_id = cached[1]
        else:
            generation = log._tab_id_generation
            try:
                # By stem, as main: the listing and this index share one read of the line.
                metadata, readable = log._read_metadata_status(path.stem)
            except Exception:
                # A read that raises skips the key, as one reporting unreadable does below.
                unread = True
                continue
            if not readable:
                unread = True
                continue
            raw = metadata.get("tab_id")
            tab_id = raw if isinstance(raw, str) else ""
            if log._tab_id_generation == generation:
                log._tab_id_by_key[key] = (stamp, tab_id)
        names.add(path.name)
        if tab_id:
            index.setdefault(tab_id, []).append(key)
    setattr(log, _NAMES, None if unread else names)
    log._tab_id_index = index


def _only_new_file(log: "ConversationLog", key: str) -> bool:
    """Whether no transcript besides *key*'s own is missing from the names the built index
    covers: one listing. A file another writer created may carry any tab id, so with one
    unseen the index cannot be amended in place. Holds the lock."""
    names = getattr(log, _NAMES, None)
    if names is None:
        return False
    facade = _facade()
    try:
        current = set(fnmatch.filter(os.listdir(log._dir), facade._TAB_ID_INDEX_GLOB))
    except OSError:
        return False
    return not current - names - {facade.transcript_stem(key) + ".jsonl"}


def note_created_tab_key(proj: "TranscriptReadProjection", key: str, tab_id: str) -> bool:
    """Add a transcript just created with *tab_id* to a built index in place.

    A built index is a snapshot of every transcript the rebuild globs, so a file
    created after it is the one entry it lacks; dropping the whole index for it made
    the next chained read glob and stat every transcript again under the owner lock,
    once per new chat (a burst of 100 chats: 100 rebuilds of a few thousand files
    each, every chained read waiting behind them). The key goes where the rebuild
    would put it, in filename order. A rebuild that already saw the file has it, and
    a stale index is left for the next read to rebuild.

    The same holds for an existing file whose FIRST tab id was just written: the
    rebuild that built the index found no tab id on it, so it sits in no chain. False
    when that cannot be shown -- the key is already in another chain, or a transcript
    another writer created is not in the index (:func:`_only_new_file`) -- and the
    caller drops the index instead; True when the index is right.
    """
    facade = _facade()
    if not tab_id or not facade.can_hold_tab_id_index_entry(key):
        return True
    chained = facade._index_key_for_stem(facade.transcript_stem(key))
    log = proj._log
    with log._lock:
        index = log._tab_id_index
        if index is None:
            return True
        if any(chained in keys for other, keys in index.items() if other != tab_id):
            return False
        if not _only_new_file(log, key):
            return False
        keys = index.setdefault(tab_id, [])
        getattr(log, _NAMES).add(facade.transcript_stem(key) + ".jsonl")
        if chained not in keys:
            keys.append(chained)
            keys.sort(key=_index_key_filename)
    return True


def note_created(proj: "TranscriptReadProjection", key: str, tab_id: str | None) -> None:
    """``history_append``: a new transcript carrying *tab_id* joins the index in place."""
    if tab_id and not note_created_tab_key(proj, key, tab_id):
        proj.invalidate_tab_id_cache()


def joins_as_only_new_file(proj: "TranscriptReadProjection", key: str, tab_id: str | None) -> bool:
    """Start *tab_id*'s chain with *key* when its file is the one the index lacks.

    A slot save writes its transcript itself, so a new chat's first save names a tab
    id the built index has no file for. Dropping the index for it made a ramp of new
    chats rebuild it, globbing and statting every transcript, once per chat (21% of
    the gateway's GIL over 2000 sessions). One listing of the directory proves the
    rest: when no transcript besides this key's own is missing from the names the
    index covers, and no chain holds this key, no other file can carry *tab_id*.
    Anything else, a stale index and a key no index holds included, is main's to answer.
    """
    log = proj._log
    facade = _facade()
    if not tab_id or not facade.can_hold_tab_id_index_entry(key):
        return False
    with log._lock:
        index = log._tab_id_index
        if index is None or tab_id in index or not _only_new_file(log, key):
            return False
        chained = facade._index_key_for_stem(facade.transcript_stem(key))
        if any(chained in keys for keys in index.values()):
            return False
        index[tab_id] = [chained]
        getattr(log, _NAMES).add(facade.transcript_stem(key) + ".jsonl")
    return True


def index_new_tab_id(log: "ConversationLog", key: str, before: Any, after: Any) -> None:
    """Keep the tab-id index right after *key*'s tab id was written as *after*.

    Only a tab id that changed moves the key between chains: every slot save writes
    the one it already has (``merge_empty_window``), and dropping the index for each
    made a burst of chats rebuild it under the log's lock while every chained read
    waited (100 chats: 254 drops, one rebuild of 29 s). A key's FIRST tab id joins
    its chain in place, as a new file's does. A tab id that moves from one value to
    another, or one the in-place add cannot prove, drops the index.
    """
    if before == after and (log._tab_id_index is None or getattr(log, _NAMES, None) is not None):
        return
    if not before and isinstance(after, str) and after:
        if note_created_tab_key(log._read_projection, key, after):
            return
    log.invalidate_tab_id_cache()


def update_metadata(proj: "SessionMetadataProjection", key: str, fields: dict) -> None:
    """``SessionMetadataProjection.update_metadata`` for a write naming a tab id.

    A legacy transcript with no metadata line is left as it is, so the tab id never
    reached its file and the index does not take it."""
    before = proj._log.get_metadata(key).get("tab_id")
    written = False

    def replacement(_path: Any, head: str | None, _rows: Any) -> bytes | None:
        # Asked again under the lock when the file moved: the last answer is the write.
        nonlocal written
        content = proj._metadata_replacement(key, head, fields)
        written = content is not None
        return content

    rewrite_metadata_line(proj._log, key, replacement)
    if written:
        index_new_tab_id(proj._log, key, before, fields["tab_id"])
