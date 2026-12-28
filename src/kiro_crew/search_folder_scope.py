"""The folder scope a session search can be narrowed to.

A scope is a set of sidebar folder ids (a folder and every folder nested under
it, resolved by the caller) plus, for sessions open tabs hold, every folder those
tabs are filed in right now. A transcript records its ``folder_id`` in its metadata
line, but open tabs' placements are live state that reaches the file only on their
next save, so their folders replace the persisted folder for the keys they name.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import TypeVar

_Slot = TypeVar("_Slot")


@dataclass(frozen=True)
class FolderScope:
    """Which sessions a folder-scoped search may reach.

    *folder_ids* is the whole set a session's folder must be in; an empty set
    matches nothing. *live_folder_of* maps open tabs' transcript keys (and
    their stems) to every folder those tabs are filed in, ``""`` for none. A
    session with no folder never matches.
    """

    folder_ids: AbstractSet[str]
    live_folder_of: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def with_open_tabs(
        cls,
        folder_ids: AbstractSet[str],
        slots: Iterable[_Slot],
        names_of: Callable[[_Slot], Iterable[str]],
        folder_of: Callable[[_Slot], str],
    ) -> FolderScope:
        """The scope of *folder_ids*, with each of *slots* judged by its current folder.

        *slots* is a snapshot of the open tabs; *names_of* gives every transcript key
        and stem a tab could be reading, and *folder_of* the folder it is filed in
        now (``""`` for none).
        """
        live: dict[str, set[str]] = {}
        if folder_ids:
            for slot in slots:
                folder = folder_of(slot)
                for name in names_of(slot):
                    live.setdefault(name, set()).add(folder)
        return cls(
            frozenset(folder_ids),
            {name: frozenset(folders) for name, folders in live.items()},
        )

    def folders_of(
        self, meta: Mapping[str, object], canonical: Callable[[str], str]
    ) -> frozenset[str]:
        """The live folders for *meta*'s session, or its persisted folder."""
        key = str(meta.get("key") or "")
        live_folders: set[str] = set()
        live_name_found = False
        for candidate in (key, canonical(key)):
            if candidate in self.live_folder_of:
                live_name_found = True
                live_folders.update(self.live_folder_of[candidate])
        if live_name_found:
            return frozenset(live_folders)
        folder = meta.get("folder_id")
        return frozenset({folder if isinstance(folder, str) else ""})

    def narrow(self, metas: Iterable[dict], canonical: Callable[[str], str]) -> list[dict]:
        """The rows of *metas* filed in one of the scope's folders, order kept."""
        return [
            meta
            for meta in metas
            if not self.folders_of(meta, canonical).isdisjoint(self.folder_ids)
        ]
