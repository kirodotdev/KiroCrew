"""``ctx.appearance_packs``: the gateway's appearance-pack library over an app's own data (seam level 21).

An app that offers avatar art needs the library the dashboard's crew appearances run:
list, read, save, recolour and delete packs, move them as bundles and fetch one from
PetDex. That code validates attacker-authored bundles and art and pins the one host a
PetDex lookup may reach, so a copy in an app would be a second validator that drifts
from the gateway's. :class:`AppearancePacks` is that library, by reference: every method
calls ``kiro_crew.appearance_packs.store.AppearanceStore`` or
``kiro_crew.appearance_packs.transfer``, imported when first used, so a check tightened
in a later release reaches the app with the wheel and nothing here is a copy.

**Rooted at the app's own data directory.** The store is built over the context's
``data_dir`` and nothing else, so the packs live in ``<data_dir>/appearances/`` and its
colour file beside them; no parameter names another directory. The dashboard's own
library under the data home is a different store this one cannot reach.

**One store per handle.** A store holds the colour maps it read and the lock that keeps
each recolour one transaction, so a handle builds its store once, on first use, and
reuses it. Two handles over one directory keep separate colour maps: an app takes the
handle from the context its startup hook is given and keeps it, as it would keep a store
it built itself.

Adds no reach: each call reads or writes only under the app's own data directory, which
the app's in-process code can already write, and :meth:`AppearancePacks.fetch_petdex_pet`
contacts only the PetDex host the library pins (``petdex.dev`` and its subdomains),
over https, with every redirect checked again.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.appearance_packs.store import AppearanceStore

__all__ = ["AppearancePacks"]


class AppearancePacks:
    """The appearance-pack library over one app's data directory (``ctx.appearance_packs``).

    Each method blocks on file or network I/O, so an app calls it through
    ``asyncio.to_thread``. The answers are the library's own: ``list_packs`` puts the
    built-in pack first, a write answers ``False`` (or ``{"ok": False, "error": ...}``)
    for input the library refuses, and no method raises for a refused input.
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)
        self._store: AppearanceStore | None = None
        self._store_lock = threading.Lock()

    def _library(self) -> AppearanceStore:
        with self._store_lock:
            if self._store is None:
                from kiro_crew.appearance_packs.store import AppearanceStore

                self._store = AppearanceStore(self._data_dir)
            return self._store

    def load(self) -> None:
        """Create the packs folder, restore a pack an interrupted save left aside, read colours."""
        self._library().load()

    def list_packs(self) -> list[dict[str, Any]]:
        """Every pack's metadata, the built-in pack first; an unreadable pack is skipped."""
        return self._library().list_packs()

    def pack_detail(self, pack_id: str) -> dict[str, Any] | None:
        """One pack with its art inlined, or ``None`` when no pack has that id."""
        return self._library().pack_detail(pack_id)

    def set_colour_map(self, pack_id: str, colours: Any) -> bool:
        """Record a recolouring of a pack; ``False`` when the input is unusable."""
        return self._library().set_colour_map(pack_id, colours)

    def delete_pack(self, pack_id: str) -> bool:
        """Delete a custom pack; ``False`` for the built-in pack or an id that names none."""
        return self._library().delete_pack(pack_id)

    def save_pack(self, pack_id: str, manifest: Any, files: Any) -> bool:
        """Create or replace a custom pack from its manifest and ``{filename: content}``."""
        return self._library().save_pack(pack_id, manifest, files)

    def export_bundle(self, pack_id: str) -> dict[str, Any] | None:
        """A portable bundle of one pack as it is now, or ``None`` when it cannot be read."""
        from kiro_crew.appearance_packs import transfer

        return transfer.export_bundle(self._library(), pack_id)

    def import_bundle(self, bundle: Any) -> dict[str, Any]:
        """Install a pack from a bundle; an id that is already taken is refused, never overwritten."""
        from kiro_crew.appearance_packs import transfer

        return transfer.import_bundle(self._library(), bundle)

    def save_sprite_pack(
        self,
        pack_id: Any,
        manifest: Any,
        sprite_base64: Any,
        filename: Any = "sprites.png",
    ) -> dict[str, Any]:
        """Save a pack whose art is one sprite sheet, given as base64."""
        from kiro_crew.appearance_packs import transfer

        return transfer.save_sprite_pack(
            self._library(), pack_id, manifest, sprite_base64, filename
        )

    def fetch_petdex_pet(self, user_input: Any) -> dict[str, Any]:
        """Look a pet up on PetDex by slug or link; ``{"ok": False, "error": ...}`` on a miss.

        Contacts only the PetDex host the library pins, over https, with every redirect
        checked again and its download cap. Writes nothing: save the answer with
        :meth:`save_sprite_pack`.
        """
        from kiro_crew.appearance_packs import transfer

        return transfer.fetch_petdex_pet(user_input)
