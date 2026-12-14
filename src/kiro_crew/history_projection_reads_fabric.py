"""The tab-id index kept in place: Runtime Fabric only.

With the fabric off every write that names a tab id drops the transcript tab-id index
and the next chained read rebuilds it, as on main. With it on, a write that only
ADDS a key to a chain (a new transcript, a key's first tab id, a save naming a tab
id the index lacks a file for) joins the built index in place, and a tab id that did
not change keeps it. Only the seams in ``history_projection_reads``,
``history_projection`` and ``history_append`` call here, each after reading the
switch.

The set of transcript names the built index covers rides on the log as
``_tab_index_names`` (``None`` until a fabric rebuild records it), under the log's
lock.
"""

from __future__ import annotations

import fnmatch
import os
from typing import TYPE_CHECKING, Any

from kiro_crew.history_rewrite import rewrite_metadata_line

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_projection import SessionMetadataProjection
    from kiro_crew.history_projection_reads import TranscriptReadProjection

_NAMES = "_tab_index_names"


def _facade() -> Any:
    from kiro_crew.history_projection_reads import _history_facade

    return _history_facade()


def _index_key_filename(key: str) -> str:
    """The filename the rebuild sorts an index key by (the inverse of ``_index_key_for_stem``)."""
    return key.replace(":", "_", 1) + ".jsonl"


def rebuild_tab_id_index(proj: "TranscriptReadProjection") -> None:
    """Main's rebuild, recording the names it globbed. Under the owner lock."""
    log = proj._log
    facade = _facade()
    index: dict[str, list[str]] = {}
    globbed = sorted(log._dir.glob(facade._TAB_ID_INDEX_GLOB))
    setattr(log, _NAMES, {path.name for path in globbed})
    for path in globbed:
        key = facade._index_key_for_stem(path.stem)
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        cached = log._tab_id_by_key.get(key)
        if cached is not None and cached[0] == stamp:
            tab_id = cached[1]
        else:
            generation = log._tab_id_generation
            log._meta_cache.pop(key, None)
            try:
                metadata, readable = log._read_metadata_status(key)
            except Exception:
                # A read that raises skips the key, as one reporting unreadable does below.
                continue
            if not readable:
                continue
            raw = metadata.get("tab_id")
            tab_id = raw if isinstance(raw, str) else ""
            if log._tab_id_generation == generation:
                log._tab_id_by_key[key] = (stamp, tab_id)
        if tab_id:
            index.setdefault(tab_id, []).append(key)
    log._tab_id_index = index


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
    when that cannot be shown -- the key is already in another chain -- and the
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
        keys = index.setdefault(tab_id, [])
        names = getattr(log, _NAMES, None)
        if names is not None:
            names.add(facade.transcript_stem(key) + ".jsonl")
        if chained not in keys:
            keys.append(chained)
            keys.sort(key=_index_key_filename)
    return True


def note_created(proj: "TranscriptReadProjection", key: str, tab_id: str | None) -> None:
    """``history_append``: a new transcript carrying *tab_id* joins the index in place."""
    if tab_id and not note_created_tab_key(proj, key, tab_id):
        proj.invalidate_tab_id_cache()


def joins_as_only_new_file(
    proj: "TranscriptReadProjection", index: dict[str, list[str]], key: str, tab_id: str
) -> bool:
    """Start *tab_id*'s chain with *key* when its file is the one the index lacks.

    A slot save writes its transcript itself, so a new chat's first save names a tab
    id the built index has no file for. Dropping the index for it made a ramp of new
    chats rebuild it, globbing and statting every transcript, once per chat (21% of
    the gateway's GIL over 2000 sessions). One listing of the directory proves the
    rest: when no transcript besides this key's own is missing from the names the
    index covers, and no chain holds this key, no other file can carry *tab_id*.
    Anything else is a rebuild. Holds the lock.
    """
    log = proj._log
    names = getattr(log, _NAMES, None)
    if names is None or tab_id in index:
        return False
    facade = _facade()
    own = facade.transcript_stem(key) + ".jsonl"
    chained = facade._index_key_for_stem(facade.transcript_stem(key))
    try:
        current = set(fnmatch.filter(os.listdir(log._dir), facade._TAB_ID_INDEX_GLOB))
    except OSError:
        return False
    if current - names - {own}:
        return False
    if any(chained in keys for keys in index.values()):
        return False
    index[tab_id] = [chained]
    names.add(own)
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
    if before == after:
        return
    if not before and isinstance(after, str) and after:
        if note_created_tab_key(log._read_projection, key, after):
            return
    log.invalidate_tab_id_cache()


def update_metadata(proj: "SessionMetadataProjection", key: str, fields: dict) -> None:
    """``SessionMetadataProjection.update_metadata`` for a write naming a tab id."""
    before = proj._log.get_metadata(key).get("tab_id")
    rewrite_metadata_line(
        proj._log,
        key,
        lambda _path, head, _rows: proj._metadata_replacement(key, head, fields),
    )
    index_new_tab_id(proj._log, key, before, fields["tab_id"])
