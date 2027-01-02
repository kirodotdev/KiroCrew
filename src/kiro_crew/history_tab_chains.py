"""Which transcript files make one chat: the tab-chain half of the read projection.

A dashboard transcript names its tab in its metadata line, and the files of one tab are
read together, in file-name order. ``ConversationLog._tab_id_index`` maps each tab to
those files; it is built from one tab id per transcript, taken from the ids the last run
saved (:mod:`kiro_crew.history_listing_store`) where the file is unchanged and from the
file otherwise.

Every other reader of a chain waits for the lock the index is built under, so no file is
read here without a limit (:mod:`kiro_crew.history_patience`). One that gives no answer is
left out of the index until it answers. A chain that is known to hold it is not read at all:
it would look whole.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import history_patience
from kiro_crew.history_cache import _METADATA_CACHE_MAX

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: The longest tab id the listing notes. Kiro Crew's own have 12 characters.
_NOTED_TAB_CHARS = 64


def _history_facade() -> Any:
    """The facade that made the log. Its config reader is loaded by the first read, not here."""
    from kiro_crew import history

    return history


def _own_key(key: str) -> str:
    """The key the index stores *key*'s own transcript under."""
    facade = _history_facade()
    return str(facade._index_key_for_stem(facade.transcript_stem(key)))


class TabChainReads:
    """The tab-chain index and the reads that name a chain, for one log."""

    def __init__(self, log: ConversationLog) -> None:
        self._log = log
        #: Index keys whose tab id still rests on the saved heads, not on their file.
        self._saved_tab_ids: set[str] = set()
        #: A transcript could not be read when the index was built, so the index may lack it.
        self._partial = False
        #: The files are being read for an index, which can miss what is written meanwhile.
        self._building = False
        #: Tabs the listing found that the index lacks, or can lack once it is built. As many as
        #: first lines are kept; one more, for the others and for an id that is too long to keep,
        #: stands under the empty key, which no index holds.
        self._found: dict[str, str] = {}

    def _chain_keys(self, key: str) -> list[str]:
        """Return the established chronological tab chain for *key* (never empty)."""
        return self.chained_keys(key) or [key]

    def chained_keys(self, key: str) -> list[str]:
        """Every transcript key ``read_messages_chained(key)`` concatenates, in order.

        EMPTY when the key carries no ``tab_id`` or the index knows no chain for
        it: the chained read then serves ``_read_messages(key)``'s object itself
        (on a cache hit the shared cached list, which callers treat as immutable
        and the fork path relies on by identity), while any indexed chain -- a
        single member included -- builds a fresh concatenation, exactly as
        before. Exposed so a caller that must validate or lock EVERY file the
        chained read touches (the derivation seam) can name them before reading;
        such a caller reads an empty result as ``[key]``.
        """
        # The line itself, without the per-turn fields kept beside the transcript
        # (``history_turn_state``): none of them names a tab, and reading them opens
        # their file, here once for every chain a request looks up.
        metadata, _state = self._log._read_metadata_state(key)
        tab_id = metadata.get("tab_id")
        if not tab_id:
            return []
        with self._log._lock:
            self._take_found()
            if self._log._tab_id_index is None or self._lacks(key, tab_id):
                self._log._rebuild_tab_id_index()
            members = (self._log._tab_id_index or {}).get(tab_id, [])
            if self._saved_tab_ids and not self._members_hold(key, tab_id, members):
                self.forget_saved_tab_ids()
                self._log._rebuild_tab_id_index()
                members = (self._log._tab_id_index or {}).get(tab_id, [])
            return list(members)

    def _lacks(self, key: str, tab_id: str) -> bool:
        """Whether the index was built while *key*'s own file, which has been read now, gave no
        answer: its chain would be read without its own rows. The owner lock is held."""
        own = _own_key(key)
        members = (self._log._tab_id_index or {}).get(tab_id, ())
        if not self._partial or own in members:
            return False
        return bool(_history_facade().can_hold_tab_id_index_entry(key))

    def _take_found(self) -> None:
        """Drop the index if it lacks a tab that the listing found. The owner lock is held. Takes
        every note: the next build sees each file that was found before it."""
        found = [self._found.popitem() for _ in range(len(self._found))]
        index = self._log._tab_id_index
        if index is not None and any(own not in index.get(tab_id, ()) for own, tab_id in found):
            self._log._tab_id_index = None

    def _members_hold(self, key: str, tab_id: str, members: list[str]) -> bool:
        """Whether *members* may be joined for *key*, whose own line names *tab_id*.

        A tab id taken from the saved heads (``history_listing_store``) is not proof
        of what a file says, and it decides whose rows are read together. So each
        other member that still rests on one has its first line read here, once, and
        a dashboard *key* must be among the members. The owner lock is held.
        """
        own = _own_key(key)
        if own not in members and _history_facade().can_hold_tab_id_index_entry(key):
            return False
        unread = [m for m in members if m != own and m in self._saved_tab_ids]
        lines = dict(history_patience.read_each(self._log._read_metadata_status, unread))
        for member in unread:
            if member not in lines:
                raise history_patience.NoAnswer(
                    f"a transcript of {key}'s chain gives no answer",
                    os.fspath(self._log._path(member)),
                )
            metadata, readable = lines[member]
            if not readable or metadata.get("tab_id") != tab_id:
                history_patience.refuse_silent(self._log._path(member))
                return False
            self._saved_tab_ids.discard(member)
        return True

    def forget_saved_tab_ids(self) -> None:
        """Have the next rebuild read every tab id from its transcript, not from the saved heads.

        For a reader that must not miss a member (a derivation, a fork): a saved id
        that is wrong could leave one out, which :meth:`_members_hold` cannot see.
        Costs one open per such transcript, once in the life of the log.
        """
        with self._log._lock:
            self._log._listing_index.saved.take_tab_ids()
            if not self._saved_tab_ids:
                return
            for member in self._saved_tab_ids:
                self._log._tab_id_by_key.pop(member, None)
            self._saved_tab_ids.clear()
            self._log._tab_id_index = None

    def _rebuild_tab_id_index(self) -> None:
        """Rebuild the tab-id chain index while the owner lock is held.

        The first rebuild starts from the ids the last run saved: one is taken when its
        transcript still has the identity it was read at, and is named in
        ``_saved_tab_ids`` until its file is read. So it opens the changed and the new
        transcripts, not all of them. One that gives no answer is left out, and its answer,
        when it comes, has the index built again.
        """
        facade = _history_facade()
        saved = self._log._listing_index.saved.take_tab_ids()

        def _tab_of(path: Path) -> str | None:
            """The tab *path* names, ``None`` when it cannot be read."""
            key = facade._index_key_for_stem(path.stem)
            generation = self._log._tab_id_generation
            try:
                stat = path.stat()
            except OSError:
                return None
            stamp = self._log._cache_identity(stat)  # as the listing tells a changed file
            cached = self._log._tab_id_by_key.get(key)
            held = saved.get(path.stem)
            if cached is not None and cached[0] == stamp:
                return cached[1]
            if held is not None and held[0] == stamp:
                tab_id = held[1]
                self._saved_tab_ids.add(key)
            else:
                self._saved_tab_ids.discard(key)
                try:
                    # By stem, the spelling the listing caches under, so the listing
                    # and this index share one read of the line.
                    metadata, readable = self._log.first_line_status(path.stem)
                except Exception:
                    # A read that raises skips the key, as one reporting unreadable does below.
                    return None
                if not readable:
                    return None
                raw = metadata.get("tab_id")
                tab_id = raw if isinstance(raw, str) else ""
            if self._log._tab_id_generation == generation:
                self._log._tab_id_by_key[key] = (stamp, tab_id)
            return tab_id

        index: dict[str, list[str]] = {}
        self._building = True
        try:
            paths = sorted(self._log._dir.glob(facade._TAB_ID_INDEX_GLOB))
            read = history_patience.read_each(_tab_of, paths, late=self.invalidate_tab_id_cache)
            # A folder that could not be listed looks empty, and an empty one costs nothing again.
            self._partial = not paths or sum(tab is not None for _path, tab in read) < len(paths)
            for path, tab_id in read:
                if tab_id:
                    index.setdefault(tab_id, []).append(facade._index_key_for_stem(path.stem))
            self._log._tab_id_index = index
        finally:  # a build that gives up has ended too
            self._building = False

    def invalidate_tab_id_cache(self) -> None:
        """Mark the owner tab-id index stale for the next chained read."""
        with self._log._lock:
            self._log._tab_id_index = None

    def note_tab_id(self, key: str, tab_id: str | None) -> None:
        """Update one already-warm tab-id chain entry when safe to do so."""
        if not _history_facade().can_hold_tab_id_index_entry(key):
            return
        if not tab_id:
            self._log.invalidate_tab_id_cache()
            return
        with self._log._lock:
            index = self._log._tab_id_index
            if index is None:
                return
            chained, keys = _own_key(key), index.get(tab_id, [])
            if chained in keys:
                return
            moved = any(chained in other for other in index.values())
            whole = self._log._tab_id_by_key and not self._partial  # built, from every file
            if moved or not (keys or whole):
                self._log.invalidate_tab_id_cache()
                return
            # A tab that a whole index lacks is new. A build would hold up every chat.
            index[tab_id] = sorted([*keys, chained], key=self._log._path)

    def found_tab(self, stem: str, tab_id: str | None) -> None:
        """The listing read *tab_id* in *stem*'s file. The next chained read has the index built
        again if it lacks the tab: another process wrote it. Takes no lock, for a build holds it
        longer than the listing may wait, so it must not touch the index a reader is using. With
        no index and no build there is nothing to note: the next build reads the file."""
        building = self._building  # asked first: a build that has ended has left its index
        index = self._log._tab_id_index
        if not tab_id or (index is None and not building):
            return
        if _history_facade().can_hold_tab_id_index_entry(stem):
            own = _own_key(stem)
            # What a standing index holds, the one that is being built can still lack.
            if building or own not in (index or {}).get(tab_id, ()):
                kept = len(self._found) < _METADATA_CACHE_MAX and len(tab_id) <= _NOTED_TAB_CHARS
                self._found[own if kept else ""] = tab_id if kept else ""
