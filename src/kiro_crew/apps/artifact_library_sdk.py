"""``ctx.artifact_library``: the person's artifact library, listed and read, never written.

The artifact library (``artifacts.py``) is the person's own: the pages, documents and
widgets their agents made. An app that copies them somewhere the person chose, such as a
cloud drive, needs to list them and read one's current content. The owner's ruling on
that reach (D8, option A) is a read-only list and read, as a declared permission shown
at install: ``hostData: ["artifacts.read"]``.

Read-only by construction. This module never calls a store method that writes (the
store's own ``get`` may backfill a record's history or assign a content token); it reads
the store's files itself, and every read goes through a pin:

* the store's root is pinned by its resolved path, each artifact's directory is opened
  through that pin (``platform_compat.PinnedDirectory.child``), which refuses a link or
  junction at the name in the open itself, and ``meta.json`` and ``current.html`` are
  read through the directory's pin, which refuses a link at the name, a hard link and
  anything but a regular file, under a size bound;
* a file-backed artifact's current content is its live source file, read the way the
  store reads it for every viewer (``artifacts_source_link._try_read_source_path``): the
  path confined to the roots the store allows, sensitive paths refused, and the bytes
  read through an ``O_NOFOLLOW`` descriptor whose opened file is checked against that
  root; when that read is refused the stored snapshot is answered and ``sourceMissing``
  says so, as the store does;
* only the current version is read, and an image artifact's binary asset is not read;
* a read holds the store's own lock across the record, its content and the live source,
  as the store's ``get`` does, so a concurrent save cannot pair one version's record with
  another's content. The list reads each record alone, outside the lock, as the store's
  own listing does: a record is replaced whole, by rename.

Every call re-reads the live declaration, the owner's approved set and the owner's
enable (``host_data_grants.grant_refusal``); a refusal raises
:class:`~kiro_crew.apps.host_data_grants.HostDataRefused` having read nothing. Every call
writes exactly one Security Event Log row however it leaves
(``host_data_grants.admitted``). A missing artifact raises the store's own
``ArtifactNotFoundError`` (a ``not_found`` row) and a malformed slug its
``ArtifactValidationError`` (a denial, ``invalid_slug``)
(:attr:`ArtifactLibrarySDK.NotFound`, :attr:`ArtifactLibrarySDK.Invalid`). Blocking, so
an app calls it off the event loop. Nothing here names an app id.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from kiro_crew.apps.host_data_grants import ARTIFACTS_READ, NOT_FOUND, HostDataRefused, admitted

logger = logging.getLogger(__name__)

#: The largest ``meta.json`` the library reads. A record holds its lifecycle events, so
#: it grows with edits; this is well past any the store writes and bounds one read.
META_MAX_BYTES = 16 * 1024 * 1024

#: The artifact kind whose content is a binary asset, which this library does not read.
IMAGE_KIND = "image"

UNREADABLE = "unreadable"
LINK_REFUSED = "link_refused"


def _store() -> Any:
    from kiro_crew.artifacts import get_default_store  # noqa: PLC0415

    return get_default_store()


def _pinned_root() -> Any:
    """The store's root, pinned by its resolved path."""
    from kiro_crew import platform_compat  # noqa: PLC0415

    root = os.path.realpath(_store().root)
    return platform_compat.PinnedDirectory(platform_compat.pin_directory(root), root)


def _record(art: Any) -> dict[str, Any]:
    return {
        "slug": art.slug,
        "name": art.name,
        "kind": art.kind,
        "version": art.version,
        "description": art.description,
        "tags": list(art.tags or []),
        "createdAt": art.created_at,
        "updatedAt": art.updated_at,
    }


def _decode(text: str, path: str) -> Any:
    """The record in *text*; raises :class:`_BadRecord` for anything the store would skip."""
    from kiro_crew.artifact_store.model import ArtifactError  # noqa: PLC0415
    from kiro_crew.artifact_store.records import decode_meta  # noqa: PLC0415

    try:
        return decode_meta(json.loads(text), Path(path))
    except (ArtifactError, ValueError, TypeError, RecursionError) as exc:
        raise _BadRecord(type(exc).__name__) from None


class _BadRecord(Exception):
    """A ``meta.json`` that is not a record the store wrote."""


class ArtifactLibrarySDK:
    """The person's artifact library for one app, read-only, under its ``hostData`` grant."""

    def __init__(self, app_name: str) -> None:
        self._app = app_name

    @property
    def NotFound(self) -> type[Exception]:  # noqa: N802 - the store's class, by reference
        from kiro_crew.artifacts import ArtifactNotFoundError  # noqa: PLC0415

        return ArtifactNotFoundError

    @property
    def Invalid(self) -> type[Exception]:  # noqa: N802 - the store's class, by reference
        from kiro_crew.artifacts import ArtifactValidationError  # noqa: PLC0415

        return ArtifactValidationError

    @staticmethod
    def is_slug(slug: str) -> bool:
        """Whether *slug* has a shape the store could have produced; reads nothing."""
        from kiro_crew.artifacts import slug_is_well_formed  # noqa: PLC0415

        return isinstance(slug, str) and slug_is_well_formed(slug)

    @staticmethod
    def _root() -> Any:
        """The store's pinned root, or a refusal when it cannot be pinned."""
        from kiro_crew.artifact_store.model import ArtifactError  # noqa: PLC0415

        try:
            return _pinned_root()
        except (OSError, ArtifactError):
            raise HostDataRefused(UNREADABLE) from None

    def list(self) -> list[dict[str, Any]]:
        """Every artifact's record, newest first, without content.

        An entry that is not a real directory, a record that cannot be read or decoded
        (not UTF-8, not JSON, not a record), and a record whose slug is not its
        directory's name are left out, as the store's own listing skips them.
        """
        with admitted(self._app, ARTIFACTS_READ, "artifact_library_list") as call:
            records: list[tuple[str, str, dict[str, Any]]] = []
            with self._root() as root:
                try:
                    names = root.names()
                except OSError:
                    raise HostDataRefused(UNREADABLE) from None
                for name in names:
                    if not self.is_slug(name):
                        continue
                    try:
                        pinned = root.child_if_real_dir(name)
                        if pinned is None:
                            continue
                        with pinned:
                            text = pinned.read_text("meta.json", max_bytes=META_MAX_BYTES)
                        art = _decode(text, os.path.join(root.path, name, "meta.json"))
                    except (OSError, ValueError, _BadRecord) as exc:
                        logger.debug("artifact library: skipping %s: %s", name, type(exc).__name__)
                        continue
                    if art.slug == name:
                        records.append((art.updated_at, art.slug, _record(art)))
            records.sort(key=lambda r: (r[0], r[1]), reverse=True)
            call.resources = f"artifacts={len(records)}"
            return [record for _updated, _slug, record in records]

    def read(self, slug: str) -> dict[str, Any]:
        """One artifact's record with its current ``content`` and ``sourceMissing``."""
        from kiro_crew.artifacts import ArtifactNotFoundError, _validate_slug  # noqa: PLC0415

        outcomes = {
            self.Invalid: ("denied", "invalid_slug"),
            ArtifactNotFoundError: (NOT_FOUND, ""),
        }
        with admitted(
            self._app, ARTIFACTS_READ, "artifact_library_read", outcomes=outcomes
        ) as call:
            slug = _validate_slug(slug)
            call.resources = f"slug={slug}"
            # The store's own root-shared lock, held as ``ArtifactStore.get`` holds it, so
            # a save cannot land between the record, the content and the live source read.
            with _store()._lock, self._root() as root:
                try:
                    pinned = root.child_if_real_dir(slug)
                except OSError:
                    raise HostDataRefused(UNREADABLE) from None
                if pinned is None:
                    if root.is_link(slug):
                        raise HostDataRefused(LINK_REFUSED)
                    raise ArtifactNotFoundError(f"artifact not found: {slug}")
                with pinned:
                    try:
                        art, content, source_missing = self._read_current(pinned, slug)
                    except FileNotFoundError:
                        raise ArtifactNotFoundError(f"artifact not found: {slug}") from None
                    except (OSError, ValueError, _BadRecord):
                        raise HostDataRefused(UNREADABLE) from None
            return {**_record(art), "content": content, "sourceMissing": source_missing}

    def _read_current(self, pinned: Any, slug: str) -> tuple[Any, str, bool]:
        """``(record, content, source_missing)`` of the artifact in *pinned*, read through it.

        Raises :class:`_BadRecord` for a record that is not this directory's own,
        ``OSError`` for a file the pinned read refuses, and ``ValueError`` for a file
        that is not UTF-8 text.
        """
        from kiro_crew.artifacts_disk import MAX_CONTENT_BYTES  # noqa: PLC0415

        meta = pinned.read_text("meta.json", max_bytes=META_MAX_BYTES)
        art = _decode(meta, os.path.join(pinned.path, "meta.json"))
        if art.slug != slug:
            raise _BadRecord("slug")
        if art.kind == IMAGE_KIND:
            return art, "", False
        # A pending mirror: the file still has the text the last save replaced.
        if art.source_path and not art.source_copy_only and not art.source_mirror_pending:
            live = self._live_source(art)
            if live is not None:
                return art, live, False
            return art, pinned.read_text("current.html", max_bytes=MAX_CONTENT_BYTES), True
        return art, pinned.read_text("current.html", max_bytes=MAX_CONTENT_BYTES), False

    @staticmethod
    def _live_source(art: Any) -> str | None:
        """A file-backed artifact's live content, read as the store reads it, or None."""
        from kiro_crew import artifacts_source_link  # noqa: PLC0415

        return artifacts_source_link._try_read_source_path(
            _store(), art.source_path, art.source_root
        )


__all__ = ["ArtifactLibrarySDK", "IMAGE_KIND", "LINK_REFUSED", "META_MAX_BYTES", "UNREADABLE"]
