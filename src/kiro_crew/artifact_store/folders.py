"""The artifact library's folder tree: ``artifact_folders.json`` and its store.

Folders are a flat list of records with ``parent_id`` pointers; membership lives on
each artifact (``Artifact.folder_id``), never here. The store has its own lock,
independent of the artifact store's, and only reaches artifacts through the
:class:`kiro_crew.artifacts.ArtifactStore` passed to the calls that need them.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from typing import List as _List
from typing import Mapping

from kiro_crew.artifact_store.model import (
    ArtifactError,
    ArtifactNotFoundError,
    ArtifactReplacedError,
    ArtifactStillPublishedError,
    ArtifactValidationError,
)
from kiro_crew.atomic_write import _write_all, read_bytes_with_retry, replace_with_retry
from kiro_crew.config.loader import config_dir

if TYPE_CHECKING:
    from kiro_crew.artifacts import ArtifactStore

# The artifact store's logger name, so log filters keyed on ``kiro_crew.artifacts``
# see folder events as well.
logger = logging.getLogger("kiro_crew.artifacts")

#: The empty generation map -- the default for :meth:`ArtifactFolderStore.delete`'s
#: ``destroyable_generations``, naming no artifact as safe to destroy. Immutable because
#: a shared mutable default is one caller away from vouching for another's artifacts.
_NO_GENERATIONS: "Mapping[str, str]" = MappingProxyType({})

#: Human-path separator for folder addressing at the MCP/API boundary
#: (e.g. ``"Opportunity Planner/Reports"``). Distinct from the display
#: breadcrumb separator (`` › ``); paths are never stored on artifacts.
FOLDER_PATH_SEP = "/"
#: Cap on folder-tree nesting depth (mirrors the chat-folder tree guard).
MAX_FOLDER_DEPTH = 20
#: Longest folder name kept, in characters; a longer one is cut to it.
_MAX_FOLDER_NAME_CHARS = 100


def _stored_order(folder: Mapping[str, Any]) -> int:
    """A folder's stored ``order`` as a sort key; one ``int()`` cannot read is 0.

    The file is loaded verbatim apart from the id check, so ``null``, a word,
    a list or ``Infinity`` from a hand edit reach here. Every value ``int()``
    reads (``"3"``, ``2.5``, ``true``) keeps the position it sorts to today.
    """
    try:
        return int(folder.get("order", 0))
    except (TypeError, ValueError, OverflowError):
        return 0


class ArtifactFolderStore:
    """Filesystem-backed store for the nested artifact-library folder tree.

    Mirrors the chat folders in ``dashboard/state_parts/sidebar_stores.py``; the
    layout is in the module docstring. Thread-safe via a coarse lock.

    A folder record is ``{id, name, order, parent_id, icon, color}``:

    * ``id`` — opaque 12-char hex (rename-safe handle).
    * ``name`` — display name (<= 100 chars).
    * ``order`` — sort order among siblings.
    * ``parent_id`` — ``""`` = root; a dangling id is tolerated as root.
    * ``icon`` — optional single-emoji glyph (may be absent).
    * ``color`` — optional ``#rrggbb`` display color (may be absent).
    """

    _FILE = "artifact_folders.json"

    def __init__(self, path: Path | None = None) -> None:
        self._path = (path or (config_dir() / self._FILE)).expanduser()
        self._lock = threading.Lock()
        self._folders: _List[dict[str, Any]] = []
        #: Per-folder icon epoch, bumped under ``self._lock`` by a manual icon set,
        #: an icon clear and a rename. A generation task captures it when scheduled,
        #: and :meth:`set_icon_if_epoch` drops the write-back if it moved. A counter,
        #: not a value pin, because a clear or a rename leaves the icon value as it
        #: was. Per folder, so an unrelated folder's change does not cancel a
        #: delivery; per store instance, so two stores over different JSON paths
        #: cannot alias ids. In memory only: in-flight tasks die with the process.
        #: Entries go on a confirmed delete. Mirrors ``_CHAT_FOLDER_ICON_EPOCHS``.
        self._icon_epochs: dict[str, int] = {}
        #: The folder file exists but could not be read at start, so ``_folders`` is
        #: not what the file holds. Cleared by the first write that reads it.
        self._unreadable = False
        self._load()

    def _bump_icon_epoch_locked(self, folder_id: str) -> None:
        """Invalidate any in-flight icon generation for this folder.

        Must be called with ``self._lock`` held -- holding the lock is what
        orders the bump against :meth:`set_icon_if_epoch`'s check, so a
        mutation can never interleave between that check and its write.
        """
        self._icon_epochs[folder_id] = self._icon_epochs.get(folder_id, 0) + 1

    def set_icon_if_epoch(
        self, folder_id: str, icon: str, expected_epoch: int
    ) -> dict[str, Any] | None:
        """Apply a generated icon only while the folder's epoch is unchanged.

        The re-find, the epoch check and the write share one critical section,
        so a manual icon set, an icon clear, or a rename that lands while
        generation was in flight wins over the stale generated result. Returns
        the updated folder, or ``None`` when the write was dropped (folder
        deleted mid-generation, or the epoch moved).

        Does NOT bump the epoch: this is the generated result landing, not a
        user-visible mutation that later generations must lose to.
        """
        with self._lock:
            self._read_again_locked()
            folder = self._by_id().get(folder_id)
            if folder is None:
                return None  # deleted mid-generation; drop the icon
            if self._icon_epochs.get(folder_id, 0) != expected_epoch:
                # Icon or name changed while generation ran -- drop the result.
                return None
            snapshot = self._snapshot()
            folder["icon"] = str(icon or "")[:16]
            self._save_or_restore(snapshot)
            return dict(folder)

    # ── persistence ───────────────────────────────────────────────────────

    def _read_disk(self) -> _List[dict[str, Any]]:
        """The folder records on disk; ``[]`` when the file is absent or not a list.

        Raises ``OSError`` when the file exists but cannot be read, and ``ValueError``
        when its content is not UTF-8 JSON.
        """
        try:
            raw = json.loads(read_bytes_with_retry(self._path).decode("utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(raw, list):
            return []
        # Drop entries lacking an id (legacy/corrupt) so downstream
        # walks never KeyError on a missing "id", and entries whose
        # id is a list or object, which no dict can key on.
        return [
            f
            for f in raw
            if isinstance(f, dict) and f.get("id") and not isinstance(f.get("id"), (list, dict))
        ]

    def _load(self) -> None:
        try:
            self._folders = self._read_disk()
        except OSError:
            # A file that is there but cannot be read is not an empty tree: the
            # next write reads it again before it changes anything.
            self._unreadable = True
            logger.warning("Failed to load artifact folders", exc_info=True)
        except Exception:  # noqa: BLE001 — a corrupt file must not crash boot
            logger.warning("Failed to load artifact folders", exc_info=True)

    def _read_again_locked(self) -> None:
        """After a read fault at start, take the file's folders in before a write.

        Called with ``self._lock`` held, first in every method that can write, so the
        write works on the tree the file holds. Raises ``OSError`` while the file
        still cannot be read, which leaves memory and file as they were. Content that
        reads but is damaged counts as no folders, as at start.
        """
        if not self._unreadable:
            return
        try:
            folders = self._read_disk()
        except ValueError:
            folders = []
        self._folders = folders
        self._unreadable = False

    def _save(self) -> None:
        """Atomic JSON write (tmp + rename), mirroring state persistence."""
        payload = json.dumps(self._folders, indent=2, sort_keys=True).encode()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), suffix=".tmp")
        try:
            try:
                _write_all(fd, payload, self._path)
                os.fsync(fd)
            finally:
                os.close(fd)
            replace_with_retry(tmp, str(self._path))
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ── internal helpers (call under lock) ────────────────────────────────

    def _snapshot(self) -> _List[dict[str, Any]]:
        return copy.deepcopy(self._folders)

    def _save_or_restore(self, snapshot: _List[dict[str, Any]]) -> None:
        """Save, or put the tree back as ``snapshot`` found it when the save fails.

        Without this a failed write leaves the change in memory only, so every read
        reports a tree a restart will not load.
        """
        try:
            self._save()
        except BaseException:
            self._folders = snapshot
            raise

    def _by_id(self) -> dict[str, dict[str, Any]]:
        return {f["id"]: f for f in self._folders if isinstance(f, dict) and f.get("id")}

    def _depth(self, folder_id: str, by_id: dict[str, dict[str, Any]] | None = None) -> int:
        """Number of ancestors above ``folder_id`` (root folder = 0). Cycle-safe.

        ``by_id`` lets a caller that measures many folders build the map once.
        """
        if by_id is None:
            by_id = self._by_id()
        depth = 0
        seen: set[str] = set()
        fid = str(by_id.get(folder_id, {}).get("parent_id") or "")
        while fid and fid in by_id and fid not in seen:
            seen.add(fid)
            depth += 1
            fid = str(by_id[fid].get("parent_id") or "")
        return depth

    def _subtree_ids(
        self, folder_id: str, by_id: dict[str, dict[str, Any]] | None = None
    ) -> set[str]:
        """All folder ids in the subtree rooted at ``folder_id`` (inclusive)."""
        if by_id is None:
            by_id = self._by_id()
        if folder_id not in by_id:
            return set()
        out: set[str] = set()
        stack = [folder_id]
        while stack:
            cur = stack.pop()
            if cur in out:
                continue
            out.add(cur)
            for f in self._folders:
                if str(f.get("parent_id") or "") == cur and f["id"] not in out:
                    stack.append(f["id"])
        return out

    @staticmethod
    def clean_name(name: Any) -> str:
        # NFC first, as the MCP tools send a name: a name pasted from macOS is decomposed.
        name = unicodedata.normalize("NFC", str(name or ""))
        # Strip again after the cut: a cut that lands on a space would keep it,
        # and resolve_path compares stored names stripped, so the next resolve
        # of the same long path would miss the folder and create another.
        cleaned = name.strip()[:_MAX_FOLDER_NAME_CHARS].rstrip()
        if not cleaned:
            raise ArtifactValidationError("folder name required")
        return cleaned

    # ── public API ────────────────────────────────────────────────────────

    def list(self) -> _List[dict[str, Any]]:
        """Return a copy of the folder records (sorted by depth-then-order)."""
        with self._lock:
            return [dict(f) for f in self._ordered()]

    def _ordered(self) -> _List[dict[str, Any]]:
        # Shallowest first: every folder at one depth comes before any deeper one,
        # and folders at the same depth sort by (order, name) whatever their parent.
        by_id = self._by_id()
        return sorted(
            self._folders,
            key=lambda f: (self._depth(f["id"], by_id), _stored_order(f), str(f.get("name", ""))),
        )

    def _next_order(self) -> int:
        """The ``order`` of a new folder: the rule chat tags and columns use.

        Called with ``self._lock`` held. Imported at call time so loading the
        artifact store does not load the dashboard state module.
        """
        from kiro_crew.dashboard.chat_tags_store import _next_order

        return _next_order(self._folders)

    def get(self, folder_id: str) -> dict[str, Any] | None:
        with self._lock:
            f = self._by_id().get(folder_id)
            return dict(f) if f else None

    def exists(self, folder_id: str) -> bool:
        if not folder_id:
            return False
        with self._lock:
            return folder_id in self._by_id()

    def subtree_ids(self, folder_id: str) -> set[str]:
        """Public view of the subtree rooted at ``folder_id`` (inclusive).

        Exists so a caller that must act on a cascade's artifacts BEFORE the cascade
        runs -- withdrawing their published copies, which this store cannot do because
        the withdrawal is async and lives a layer up -- can enumerate them without
        reaching into a private method.
        """
        with self._lock:
            return self._subtree_ids(folder_id)

    def create(self, name: str, parent_id: str = "", color: str = "") -> dict[str, Any]:
        """Create a folder under ``parent_id`` (``""`` = root)."""
        name = self.clean_name(name)
        color = self.clean_color(color)
        with self._lock:
            self._read_again_locked()
            parent_id = str(parent_id or "")
            by_id = self._by_id()
            if parent_id and parent_id not in by_id:
                raise ArtifactValidationError(f"parent folder not found: {parent_id}")
            if parent_id and self._depth(parent_id) + 1 >= MAX_FOLDER_DEPTH:
                raise ArtifactValidationError(
                    f"folder nesting exceeds max depth {MAX_FOLDER_DEPTH}"
                )
            snapshot = self._snapshot()
            folder = {
                "id": uuid.uuid4().hex[:12],
                "name": name,
                "order": self._next_order(),
                "parent_id": parent_id,
            }
            if color:
                folder["color"] = color
            self._folders.append(folder)
            self._save_or_restore(snapshot)
            logger.info(
                "artifact folder created: id=%s name=%s parent=%s",
                folder["id"],
                name,
                parent_id or "(root)",
            )
            return dict(folder)

    def rename(self, folder_id: str, name: str) -> tuple[dict[str, Any], int]:
        """Rename, returning the folder AND the icon epoch this rename produced.

        The epoch comes back from inside the same critical section as the bump,
        which is the only way a caller can arm background icon generation
        safely. Renaming and then READING the epoch back would be two lock
        acquisitions: a competing manual icon set landing between them bumps the
        epoch again, the later read would capture THAT epoch, and the generated
        icon would then satisfy :meth:`set_icon_if_epoch` and clobber the manual
        pick -- the very race the epoch exists to prevent. Returning it closes
        that window by construction, because there is no read to lose.

        The tuple is deliberately the ONLY spelling of this mutation: a
        dict-returning ``rename`` alongside it would be a second spelling of one
        write, and the two would drift.
        """
        name = self.clean_name(name)
        with self._lock:
            self._read_again_locked()
            folder = self._by_id().get(folder_id)
            if folder is None:
                raise ArtifactNotFoundError(f"folder not found: {folder_id}")
            snapshot = self._snapshot()
            folder["name"] = name
            # An in-flight icon was derived from the OLD name -- invalidate it.
            self._bump_icon_epoch_locked(folder_id)
            self._save_or_restore(snapshot)
            return dict(folder), self._icon_epochs[folder_id]

    def reparent(self, folder_id: str, new_parent: str = "") -> dict[str, Any]:
        """Move a folder under ``new_parent`` (``""`` = root). Cycle-guarded."""
        with self._lock:
            self._read_again_locked()
            by_id = self._by_id()
            folder = by_id.get(folder_id)
            if folder is None:
                raise ArtifactNotFoundError(f"folder not found: {folder_id}")
            new_parent = str(new_parent or "")
            if new_parent:
                if new_parent not in by_id:
                    raise ArtifactValidationError(f"parent folder not found: {new_parent}")
                subtree = self._subtree_ids(folder_id, by_id)
                # Cycle guard: a folder may not become its own descendant.
                if new_parent in subtree:
                    raise ArtifactValidationError(
                        "cannot move a folder into itself or one of its descendants"
                    )
                # Depth guard: the deepest node in the moved subtree must still
                # fit under MAX_FOLDER_DEPTH at the destination — otherwise two
                # shallow subtrees could be merged past the limit that create()
                # and resolve_path() enforce.
                base_depth = self._depth(folder_id, by_id)
                subtree_height = max(self._depth(sid, by_id) for sid in subtree) - base_depth
                if self._depth(new_parent, by_id) + 1 + subtree_height >= MAX_FOLDER_DEPTH:
                    raise ArtifactValidationError(
                        f"folder nesting exceeds max depth {MAX_FOLDER_DEPTH}"
                    )
            snapshot = self._snapshot()
            folder["parent_id"] = new_parent
            self._save_or_restore(snapshot)
            return dict(folder)

    def set_icon(self, folder_id: str, icon: str) -> dict[str, Any]:
        with self._lock:
            self._read_again_locked()
            folder = self._by_id().get(folder_id)
            if folder is None:
                raise ArtifactNotFoundError(f"folder not found: {folder_id}")
            snapshot = self._snapshot()
            folder["icon"] = str(icon or "")[:16]
            # A manual set OR a clear (icon == "") invalidates any in-flight
            # generation: its result was derived before the user's choice.
            self._bump_icon_epoch_locked(folder_id)
            self._save_or_restore(snapshot)
            return dict(folder)

    @staticmethod
    def clean_color(color: str) -> str:
        """Validate a folder color: ``""`` (none) or a ``#rrggbb`` hex value."""
        color = str(color or "").strip()
        if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ArtifactValidationError("folder color must be a #rrggbb hex value")
        return color.lower()

    def set_color(self, folder_id: str, color: str) -> dict[str, Any]:
        """Set (or clear, with ``""``) the folder's display color."""
        color = self.clean_color(color)
        with self._lock:
            self._read_again_locked()
            folder = self._by_id().get(folder_id)
            if folder is None:
                raise ArtifactNotFoundError(f"folder not found: {folder_id}")
            snapshot = self._snapshot()
            if color:
                folder["color"] = color
            else:
                folder.pop("color", None)
            self._save_or_restore(snapshot)
            return dict(folder)

    def reorder(self, orders: _List[dict[str, Any]]) -> None:
        """Apply ``[{id, order}, ...]`` sibling ordering (minimal patch).

        Every order is converted before any folder changes, and a failed save
        restores the tree, so an error never leaves a half-applied ordering.
        """
        with self._lock:
            self._read_again_locked()
            snapshot = self._snapshot()
            by_id = self._by_id()
            updates: _List[tuple[str, int]] = []
            for entry in orders:
                if not isinstance(entry, dict):
                    continue
                fid = entry.get("id")
                if fid in by_id and "order" in entry:
                    updates.append((fid, int(entry["order"])))
            for fid, order in updates:
                by_id[fid]["order"] = order
            self._save_or_restore(snapshot)

    def resolve_path(
        self, ref: str, *, create_missing: bool = False, as_parent: bool = False
    ) -> str:
        """Resolve a folder id OR a human path to a folder id.

        ``ref`` may be:

        * ``""`` / ``None`` / ``"root"`` (case-insensitive) → ``""`` (root).
        * an existing folder id → returned as-is.
        * a ``/``-separated path (``"A/B/C"``) → walked segment-by-segment
          from the root by (case-insensitive) name. When ``create_missing``
          is True, missing segments are created (``mkdir -p`` semantics);
          otherwise a missing segment raises :class:`ArtifactNotFoundError`.
          A folder whose own name holds the separator (``"UI/UX"``) is listed
          with that path, which the walk splits: where the walk misses before
          creating anything, the longest run of leading segments that IS a
          listed folder path (:meth:`breadcrumb`, compared segment by segment as
          the walk compares names) carries it on from that folder. The walk runs
          first, so a path that resolved by name still resolves the same way.

        ``as_parent`` is for a path a new folder will be created under: a missing
        segment too deep to hold that child is refused here, before anything is
        saved, rather than by the create after the path was.

        Returns the resolved leaf folder id (``""`` for root).
        """
        ref = str(ref or "").strip()
        if not ref or ref.lower() == "root":
            return ""
        with self._lock:
            if create_missing:
                self._read_again_locked()
            by_id = self._by_id()
            if ref in by_id:
                return ref
            segments = [s.strip() for s in ref.split(FOLDER_PATH_SEP) if s.strip()]
            if not segments:
                return ""
            parent = ""
            # All-or-nothing: if a later segment fails the depth guard (or a
            # non-create lookup misses), roll back any folders appended during
            # this attempt so in-memory state never drifts from disk.
            snapshot_len = len(self._folders)
            created_any = False
            # The same truncation create applies, so a segment over _MAX_FOLDER_NAME_CHARS
            # matches its stored folder instead of minting a duplicate.
            norm = tuple(self.clean_name(seg).lower() for seg in segments)
            listed: dict[tuple[str, ...], str] | None = None
            i = 0
            try:
                while i < len(norm):
                    seg, seg_norm = segments[i], norm[i]
                    match = next(
                        (
                            f
                            for f in self._folders
                            if str(f.get("parent_id") or "") == parent
                            and str(f.get("name", "")).strip().lower() == seg_norm
                        ),
                        None,
                    )
                    if match is None and not created_any:
                        if listed is None:
                            listed = self._listed_paths_locked(by_id)
                        jump = next((j for j in range(len(norm), i, -1) if norm[:j] in listed), 0)
                        if jump:
                            parent, i = listed[norm[:jump]], jump
                            continue
                    if match is None:
                        if not create_missing:
                            raise ArtifactNotFoundError(f"folder path not found: {ref}")
                        if parent and self._depth(parent) + 1 + as_parent >= MAX_FOLDER_DEPTH:
                            raise ArtifactValidationError(
                                f"folder nesting exceeds max depth {MAX_FOLDER_DEPTH}"
                            )
                        match = {
                            "id": uuid.uuid4().hex[:12],
                            "name": self.clean_name(seg),
                            "order": self._next_order(),
                            "parent_id": parent,
                        }
                        self._folders.append(match)
                        created_any = True
                    parent = match["id"]
                    i += 1
            except (ArtifactValidationError, ArtifactNotFoundError):
                # Discard folders appended during this failed attempt.
                del self._folders[snapshot_len:]
                raise
            if created_any:
                try:
                    self._save()
                except BaseException:
                    # Nothing reached disk, so the appended folders go as well.
                    del self._folders[snapshot_len:]
                    raise
            return parent

    def _listed_paths_locked(self, by_id: dict[str, dict[str, Any]]) -> dict[tuple[str, ...], str]:
        """Each folder's listed path, as the walk's lowercased segments, to its id.

        Called with ``self._lock`` held. Where two folders list the same path, the
        first in listing order keeps it.
        """
        out: dict[tuple[str, ...], str] = {}
        for f in self._ordered():
            path = self._path_of(by_id, f["id"], FOLDER_PATH_SEP)
            key = tuple(
                self.clean_name(s).lower() for s in path.split(FOLDER_PATH_SEP) if s.strip()
            )
            out.setdefault(key, str(f["id"]))
        return out

    def breadcrumb(self, folder_id: str, sep: str = FOLDER_PATH_SEP) -> str:
        """Render a folder's ancestry root→leaf as a ``sep``-joined path."""
        if not folder_id:
            return ""
        with self._lock:
            return self._path_of(self._by_id(), folder_id, sep)

    def breadcrumbs(self, sep: str = FOLDER_PATH_SEP) -> dict[str, str]:
        """:meth:`breadcrumb` of every folder, from one lock hold and one id map."""
        with self._lock:
            by_id = self._by_id()
            return {fid: self._path_of(by_id, fid, sep) for fid in by_id}

    @staticmethod
    def _path_of(by_id: dict[str, dict[str, Any]], folder_id: str, sep: str) -> str:
        names: _List[str] = []
        seen: set[str] = set()
        fid = folder_id
        while fid and fid in by_id and fid not in seen:
            seen.add(fid)
            names.append(str(by_id[fid].get("name", "")))
            fid = str(by_id[fid].get("parent_id") or "")
        names.reverse()
        return sep.join(n for n in names if n)

    def item_counts(self, artifact_store: "ArtifactStore") -> dict[str, int]:
        """Direct-artifact count per folder id (unfiled excluded)."""
        counts: dict[str, int] = {}
        for art in artifact_store.list():
            fid = getattr(art, "folder_id", "") or ""
            if fid:
                counts[fid] = counts.get(fid, 0) + 1
        return counts

    def list_with_counts(self, artifact_store: "ArtifactStore") -> _List[dict[str, Any]]:
        """Folders enriched with a computed, non-persisted ``item_count``."""
        counts = self.item_counts(artifact_store)
        return [{**f, "item_count": counts.get(f["id"], 0)} for f in self.list()]

    def delete(
        self,
        folder_id: str,
        *,
        delete_contents: bool,
        artifact_store: "ArtifactStore",
        destroyable_generations: "Mapping[str, str]" = _NO_GENERATIONS,
    ) -> dict[str, Any]:
        """Delete a folder. ``delete_contents`` picks the semantics:

        * **False (safe, default)** — delete only this folder; re-parent its
          direct child folders and artifacts to this folder's parent (root if
          none). Descendant folders travel up with their re-parented parent.
        * **True (cascade)** — permanently delete the whole subtree: every
          descendant artifact (via the guarded :meth:`ArtifactStore.delete`)
          and every descendant folder.

        ``destroyable_generations`` maps the slug of each artifact the caller has made
        safe to destroy to that artifact's ``created_at``. A descendant whose slug is
        absent is left in place and reported under ``unguarded_artifact_slugs``; one whose
        slug is present but whose stamp differs is a REPLACEMENT and is left in place and
        reported under ``replaced_artifact_slugs``. It defaults to EMPTY rather than to
        everything, so a cascade whose caller forgot to name its victims empties nothing
        and says which artifacts it left, instead of destroying a subtree nobody vouched
        for. Unread when ``delete_contents`` is false, which destroys no artifact at all.

        A slug is not an identity, which is why the stamp travels with it: the caller draws
        this map up before withdrawing published copies, that withdrawal awaits the
        network per copy, and a freed slug is re-minted identically. So an artifact the
        caller named can be deleted and a same-titled newcomer can take the name while the
        pass runs, and a slug-only map would match the newcomer and destroy it with no
        undo -- reported as an ordinary deletion, indistinguishable from the intended
        victim.

        The caller holding each listed artifact's publication guard is what makes the
        map meaningful: a first publish uploads its object before writing the
        record naming it, so ``refuse_if_published`` below cannot see one that is
        in flight, and an artifact filed into this subtree after the caller drew
        up its list is exactly the artifact whose publish this store cannot
        observe. Leaving it alone costs a folder that does not fully empty, which
        the owner deletes again; destroying it can strand a world-readable copy
        whose only handle goes with it.

        Returns a summary dict describing what changed.
        """
        # Phase 1 (under folder lock): mutate the folder tree, decide the
        # affected id set. Phase 2 (outside the lock): touch the artifact
        # store, which has its own independent lock.
        with self._lock:
            self._read_again_locked()
            by_id = self._by_id()
            folder = by_id.get(folder_id)
            if folder is None:
                raise ArtifactNotFoundError(f"folder not found: {folder_id}")
            parent = str(folder.get("parent_id") or "")
            snapshot = self._snapshot()
            if delete_contents:
                affected_ids = self._subtree_ids(folder_id)
            else:
                affected_ids = {folder_id}
                # Re-parent direct child folders up to this folder's parent.
                for f in self._folders:
                    if str(f.get("parent_id") or "") == folder_id:
                        f["parent_id"] = parent
            self._folders = [f for f in self._folders if f.get("id") not in affected_ids]
            self._save_or_restore(snapshot)
            # Pop the icon epochs only after _save() succeeds. A failed save leaves
            # the folder on disk, to return on reload, and a reset epoch would let
            # a stale generation clobber its manual icon. Popping after a confirmed
            # delete keeps the registry from growing with every deleted id.
            for _gone in affected_ids:
                self._icon_epochs.pop(_gone, None)

        # Phase 2: artifacts. ``affected_ids`` is the subtree for a cascade, or
        # just this folder on the re-parent path.
        #
        # This runs OUTSIDE the folder lock: the artifact store has its own lock,
        # and holding both invites lock-order deadlocks. So a concurrent
        # ``ArtifactStore.set_folder()`` can file an artifact into the deleted
        # folder id before this scan.
        #
        # Re-parent path: harmless. The artifact keeps a dangling ``folder_id``,
        # which every reader shows as Unfiled (``list(folder=)``, the tree view).
        #
        # Cascade path: not harmless, because it destroys. The caller withdrew
        # and cleared every published copy in the subtree first, so an artifact
        # still published here arrived after that preflight, and deleting it
        # would erase the only handle that can take its copy down. ``delete``
        # refuses it under the same lock as the removal; a check in this loop
        # would be check-then-act over a snapshot. Phase 1 cannot be rolled back,
        # so a kept artifact survives as Unfiled. To clean it up, the owner
        # restores access to the destination, withdraws the copy, then deletes
        # it. Unpublishing alone does not help: it refuses on an unreachable
        # destination for the same reason.
        deleted_slugs: _List[str] = []
        reparented_slugs: _List[str] = []
        kept_published_slugs: _List[str] = []
        unguarded_slugs: _List[str] = []
        replaced_slugs: _List[str] = []
        for art in artifact_store.list():
            fid = getattr(art, "folder_id", "") or ""
            if fid not in affected_ids:
                continue
            if delete_contents:
                expect = destroyable_generations.get(art.slug)
                if expect is None:
                    # Joined the subtree after the caller built its guarded set, so
                    # its publication state cannot be settled here: a first publish
                    # in flight has uploaded its object but written no record yet.
                    # It is kept either way (shown as Unfiled); the record only
                    # picks the report list, published or unguarded.
                    if art.publication is not None:
                        kept_published_slugs.append(art.slug)
                    else:
                        unguarded_slugs.append(art.slug)
                    logger.warning(
                        "cascade left %s alone: it joined the subtree outside the "
                        "caller's guarded set, so a publish in flight for it cannot be "
                        "ruled out",
                        art.slug,
                    )
                    continue
                try:
                    artifact_store.delete(
                        art.slug, refuse_if_published=True, expect_created_at=expect
                    )
                    deleted_slugs.append(art.slug)
                except ArtifactReplacedError:
                    # The artifact the caller named is already gone and a newcomer holds
                    # its slug. Nobody asked for the newcomer to be destroyed, and the
                    # removal has no undo, so it survives unfiled like a kept one.
                    replaced_slugs.append(art.slug)
                    logger.warning(
                        "cascade kept %s: the artifact under this slug was replaced "
                        "after the caller named it, so destroying it would take one "
                        "nobody asked to delete",
                        art.slug,
                    )
                except ArtifactStillPublishedError:
                    kept_published_slugs.append(art.slug)
                    logger.warning(
                        "cascade kept %s: still published, so destroying it would "
                        "strand a public copy with no withdrawal handle",
                        art.slug,
                    )
                except ArtifactError as exc:  # pragma: no cover — best-effort
                    logger.warning("cascade delete failed for %s: %s", art.slug, exc)
            else:
                artifact_store.set_folder(art.slug, parent)
                reparented_slugs.append(art.slug)
        logger.info(
            "artifact folder deleted: id=%s cascade=%s folders=%d artifacts=%d",
            folder_id,
            delete_contents,
            len(affected_ids),
            len(deleted_slugs) if delete_contents else len(reparented_slugs),
        )
        return {
            "deleted_folder_ids": sorted(affected_ids),
            "deleted_artifact_slugs": deleted_slugs,
            "kept_published_artifact_slugs": kept_published_slugs,
            "unguarded_artifact_slugs": unguarded_slugs,
            "replaced_artifact_slugs": replaced_slugs,
            "reparented_artifact_slugs": reparented_slugs,
            "reparented_to": parent,
            "delete_contents": delete_contents,
        }
