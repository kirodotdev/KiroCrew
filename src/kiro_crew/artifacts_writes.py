"""Content writes of an ``ArtifactStore``: create (and ``check_create``, its refusals
without the write), image create, update, settle-blank.

Each write validates its fields, takes the store lock, writes the content (the store's
copy or the live ``source_path`` file), records versions and lifecycle events, and
fires the change listener outside the lock.

Each function here is an ``ArtifactStore`` method: the class binds it by name, so it
reads the store's own state on the instance, and a patch of the method on the class or
on an instance reaches every caller.

Instance fields read: ``_lock``.
Instance fields written: none.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac as _hmac
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import artifacts_source_link as _source_link
from kiro_crew import hooks, milestones
from kiro_crew.artifact_store import dashboard_package as _dashboard
from kiro_crew.artifact_store import records as _records
from kiro_crew.artifact_store import rules as _rules
from kiro_crew.artifact_store.images import (
    _IMAGE_MIME_EXT,
    IMAGE_NEEDS_PICTURE,
    _sniff_image_dimensions,
)
from kiro_crew.artifact_store.model import (
    Artifact,
    ArtifactConflictError,
    ArtifactReplacedError,
    ArtifactValidationError,
    ImageMetadata,
)
from kiro_crew.artifact_store.rules import (
    _infer_kind,
    _validate_description,
    _validate_kind,
    _validate_name,
    _validate_slug,
    _validate_source,
    _validate_source_path,
    _validate_tags,
    detect_editor_kind,
)
from kiro_crew.artifacts_disk import (
    _TOKEN_RE,
    MAX_CONTENT_BYTES,
    MAX_VERSIONS,
    _now_iso,
    _validate_content,
)
from kiro_crew.deploy.webapp_types import WebAppMetadata
from kiro_crew.metrics.events import ARTIFACTS_CREATED, emit_counter

if TYPE_CHECKING:
    from kiro_crew.artifacts import ArtifactStore

#: The store's own logger, shared with :mod:`kiro_crew.artifacts`, so a log filter or
#: capture keyed on that name sees this code's records.
logger = logging.getLogger("kiro_crew.artifacts")

#: The newest ``created_at`` each artifact root holds, keyed by the resolved root as
#: the store lock is, and read and written only under that lock. Seeded from the
#: records on disk the first time a root creates in this process, and moved on only
#: once a create's record is written.
#: shortcut: one process's view; a create by another process on the same root
#: is not seen until this one restarts. Upgrade to a stored mark if one appears.
_created_high_water: dict[str, datetime] = {}

#: The mark of a root whose records carry no stamp: every clock reading is after it.
_NO_STAMP = datetime.min.replace(tzinfo=timezone.utc)


def _instant(stamp: str) -> datetime | None:
    """*stamp* as an aware UTC instant (a naive one is read as UTC), or ``None``."""
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _mark_key(store: ArtifactStore) -> str:
    return str(store._root.resolve(strict=False))


def _newest_created_at(store: ArtifactStore) -> tuple[datetime, bool]:
    """The newest ``created_at`` among *store*'s records, and whether every record
    was read. Caller holds its lock."""
    newest, complete = _NO_STAMP, True
    # Each folder's record is read, never probed first: a probe such as
    # ``Path.exists`` answers ``False`` for a folder it may not enter on some
    # Pythons, which would make a scan that missed a record look complete.
    try:
        children = list(store._root.iterdir())
    except FileNotFoundError:
        return newest, True
    except OSError:  # a root it may not list: the clock stands, as with no mark
        return newest, False
    for child in children:
        try:
            art = store._read_meta_file(child / "meta.json")
        except (FileNotFoundError, NotADirectoryError):  # not an artifact folder
            continue
        except OSError:  # denied, held open or unreadable for now: it may be the newest
            complete = False
            continue
        except Exception:  # a malformed record has no stamp to keep ahead of
            continue
        when = _instant(art.created_at)
        if when is not None and when > newest:
            newest = when
    return newest, complete


def _creation_stamp(store: ArtifactStore) -> str:
    """The ``created_at`` of a new artifact: the clock, kept after every earlier one.

    The lists sort by ``created_at`` and page after an id, so a stamp at or before a
    row a caller already holds would land behind its cursor and never be returned.
    When the clock does not read later than the newest stamp (a tie, or a backward
    step), the new one is that stamp plus one microsecond. Caller holds *store*'s
    lock, and calls :func:`_note_created` once the record is written.
    """
    now = _now_iso()
    key = _mark_key(store)
    mark = _created_high_water.get(key)
    if mark is None:
        mark, complete = _newest_created_at(store)
        if complete:
            _created_high_water[key] = mark
    when = _instant(now)
    if when is None or when > mark:
        return now
    try:
        stepped = mark + timedelta(microseconds=1)
    except OverflowError:  # a stamp at the last instant has no later one: the clock stands
        return now
    return stepped.isoformat(timespec="microseconds")


def _note_created(store: ArtifactStore, stamp: str) -> None:
    """Make *stamp*, the ``created_at`` of a record now on disk, its root's newest.

    A root whose first scan missed a record keeps no mark, so its next create scans
    again. Caller holds *store*'s lock.
    """
    key = _mark_key(store)
    mark, when = _created_high_water.get(key), _instant(stamp)
    if mark is not None and when is not None and when > mark:
        _created_high_water[key] = when


def _write_back_can_replace(real: str) -> bool:
    """True when the write-back could replace *real*: the file is writable and its folder
    can be opened and written."""
    folder = os.path.dirname(real)
    return os.access(real, os.W_OK) and os.access(folder, os.R_OK | os.W_OK | os.X_OK)


def refuse_source_over_cap(
    store: ArtifactStore, source_path: str, source_root: str = "", *, for_save: bool = True
) -> None:
    """Refuse to replace a linked file larger than :data:`MAX_CONTENT_BYTES`.

    The live read of such a file stops at the cap, so any text built from it (a
    save from the page, an agent's update, a revert to a version a Snapshot read)
    holds only the first part, and writing it back would cut off the rest. The
    size is read off the file now, so a file that grew after it was read is
    refused too.

    The size is the opened descriptor's, through the same descriptor-pinned read
    the live read uses, so only a file that read would accept is measured: a
    regular file with one link, opened without following a link, whose real path
    lies inside the allowed roots and is not sensitive, and whose pointer as given
    the live read does not refuse as written. Any other is left to the
    write-back, which does not replace it and keeps the save as the artifact's own
    copy, so nothing about it is reported. With *for_save* (the default) the file
    and its folder must also be writable, since the write-back renames a new file
    into that folder and keeps a save it cannot write as a copy; relocate passes
    ``for_save=False``, because linking any file over the cap serves only its first
    part.
    """
    from kiro_crew.platform_compat import names_a_verbatim_only_file, strip_extended_length_prefix
    from kiro_crew.security import as_written_refusal

    try:
        resolved = Path(source_path).expanduser().resolve()
        if names_a_verbatim_only_file(resolved):
            return
        p = strip_extended_length_prefix(resolved)
        handed = os.path.abspath(os.path.expanduser(source_path))
        if as_written_refusal(str(p), pre_resolved=True, handed=handed):
            return
        allowed = store.allowed_source_roots(source_root)
        containing = next((r for r in allowed if p == r or p.is_relative_to(r)), None)
        if containing is None:
            return
        # A zero-byte limit reads at most one byte, and a file holding more is
        # answered with the opened descriptor's size.
        hooks.safe_read_file_bytes_nolink(
            str(p),
            within_root=str(containing),
            max_bytes=0,
            opened_path_allowed=_write_back_can_replace if for_save else None,
        )
        return
    except hooks.FileTooLargeError as exc:
        size = exc.size
    except (OSError, ValueError, RuntimeError):
        # RuntimeError: a symlink loop, which ``resolve`` raises before Python 3.13.
        return
    if size is not None and size > MAX_CONTENT_BYTES:
        raise ArtifactValidationError(
            f"the linked file {Path(source_path).name} is over the {MAX_CONTENT_BYTES}-byte "
            "limit for a file Kiro Crew can save back to: only its first part can be read, "
            "so saving would cut off the rest; nothing was written"
        )


def _checked_fields(
    name: str,
    content: str,
    kind: str | None,
    source: str,
    description: str,
    tags: list[str] | None,
    source_path: str,
    source_root: str,
) -> tuple[str, str, str, bool, str, str, list[str], str, str]:
    """:func:`create`'s field checks: the stored form of each field, or the refusal.

    Returns ``(name, content, kind, kind_auto, source, description, tags,
    source_path, source_root)``.
    """
    # Text stored under this kind is a record whose picture never loads: only
    # :func:`create_image` writes the bytes the page asks for.
    if kind == "image":
        raise ArtifactValidationError(IMAGE_NEEDS_PICTURE)
    name = _validate_name(name)
    content = _validate_content(content)
    source_path = _validate_source_path(source_path)
    source_root = _validate_source_path(source_root, "source_root") if source_path else ""
    # Infer the kind when the caller didn't pin one (explicit kind always
    # wins). Runs after _validate_content because the sniff reads the content.
    #
    # A BLANK document, which the library's "New artifact" action creates, has
    # nothing to sniff. Default it to markdown and mark the kind auto-assigned, so
    # the first real content write can settle it into json / svg (see
    # :func:`detect_editor_kind`).
    kind_auto = kind is None and not source_path and not content.strip()
    if kind_auto:
        kind = "markdown"
    kind = _validate_kind(_infer_kind(content, source_path, kind))
    if kind == _dashboard.DASHBOARD_KIND:
        # A dashboard artifact's content is a LAYOUT PACKAGE, so the write
        # gate runs here rather than at each caller: every create reaches
        # this line, and the stored bytes are the canonical form so a later
        # layout comparison cannot be perturbed by the author's whitespace.
        #
        # A live file pointer is refused outright. The store validates what
        # it writes, but a linked file is read back from disk on every get,
        # where an edit made outside the store would reach the page as a
        # package nothing checked.
        if source_path:
            raise ArtifactValidationError(
                "a dashboard package is store-owned: kind='dashboard' takes no "
                "source_path, because a linked file is read back unvalidated"
            )
        content = _dashboard.canonical_package_content(content)
    source = _validate_source(source)
    description = _validate_description(description)
    tags_list = _validate_tags(tags)
    return name, content, kind, kind_auto, source, description, tags_list, source_path, source_root


def check_create(
    self: ArtifactStore,
    *,
    name: str,
    content: str,
    slug: str | None = None,
    kind: str | None = None,
    source: str = "chat",
    description: str = "",
    tags: list[str] | None = None,
    source_path: str = "",
    source_root: str = "",
) -> None:
    """Raise what :meth:`create` would refuse these fields with, and write nothing.

    For a caller with a step before the create that cannot be undone -- a save's
    mkdir -p of the folder it names -- so a refused save is refused before that step.
    The slug is checked, not claimed: a concurrent create can still take it.
    """
    name = _checked_fields(
        name, content, kind, source, description, tags, source_path, source_root
    )[0]
    with self._lock:
        self._claim_slug(slug, name)


def create(
    self: ArtifactStore,
    *,
    name: str,
    content: str,
    slug: str | None = None,
    kind: str | None = None,
    source: str = "chat",
    description: str = "",
    tags: list[str] | None = None,
    source_path: str = "",
    source_root: str = "",
    source_copy_only: bool = False,
    folder_id: str = "",
    session_key: str = "",
    webapp_metadata: "WebAppMetadata | None" = None,
    auto_registered: bool = False,
    goal_report: bool = False,
    created_by_grant: str = "",
    created_by_app: str = "",
) -> Artifact:
    """Persist a new artifact and return it.

    If ``slug`` is omitted, one is derived from ``name`` and disambiguated
    (``foo``, ``foo-2``, ``foo-3`` ...) so concurrent saves of artifacts
    with the same name don't collide.

    ``source_path`` is the original filesystem path for file-backed
    artifacts (e.g. when 'Save as artifact' is used from the file
    viewer). It's stored as metadata only — the artifact's authoritative
    content lives in ``current.html`` from then on; we never write back
    to ``source_path``.

    ``source_root`` is the directory that AUTHORIZES reads of
    ``source_path`` — the project (or git repo) root a promoted file was
    linked from, as decided by
    :func:`kiro_crew.artifact_source.classify_source`. Required for a link
    outside ``$HOME`` and the data home; ignored (forced empty) when
    ``source_path`` is empty, since a root with nothing to authorize is
    meaningless metadata.

    ``auto_registered=True`` marks the record as machine-created from a
    chat-emitted widget, making it sweepable by
    :meth:`prune_auto_widgets` while it remains unpinned. Only
    :mod:`kiro_crew.widget_artifacts` should set it.

    ``goal_report=True`` marks a crewmate's weekly report or monthly review
    (:attr:`Artifact.goal_report`). Only
    :func:`kiro_crew.dashboard.goal_reminder.save_report` should set it.

    ``created_by_grant`` names the Crew API grant whose app credential creates the
    artifact (:attr:`Artifact.created_by_grant`). Only
    :mod:`kiro_crew.dashboard.crew_api_artifacts` should set it.

    ``created_by_app`` names the installed app whose own app token creates the
    artifact (:attr:`Artifact.created_by_app`). Only ``POST /api/artifacts``
    (:func:`kiro_crew.dashboard.handlers.artifacts.creating_app`) should set it.
    """
    name, content, kind, kind_auto, source, description, tags_list, source_path, source_root = (
        _checked_fields(name, content, kind, source, description, tags, source_path, source_root)
    )
    if not isinstance(created_by_grant, str):
        raise ArtifactValidationError("created_by_grant must be str")
    if not isinstance(created_by_app, str):
        raise ArtifactValidationError("created_by_app must be str")

    with self._lock:
        slug, collided_with = self._claim_slug(slug, name)

        now = _creation_stamp(self)
        art = Artifact(
            slug=slug,
            name=name,
            kind=kind,
            kind_auto=kind_auto,
            source=source,
            description=description,
            tags=tags_list,
            version=1,
            created_at=now,
            updated_at=now,
            content=content,
            source_path=source_path,
            source_root=source_root,
            source_copy_only=source_copy_only,
            folder_id=folder_id or "",
            session_key=session_key[:256] if session_key else "",
            auto_registered=bool(auto_registered),
            goal_report=bool(goal_report),
            created_by_grant=created_by_grant,
            created_by_app=created_by_app,
            version_kinds={"1": kind},
            webapp_metadata=webapp_metadata,
            slug_collided_with=collided_with,
        )
        # New artifacts get `events_backfilled=True`: their history starts here,
        # so there is nothing earlier to synthesize.
        self._append_event(
            art,
            type="created",
            by=source if source != "chat" else "agent",
            version=1,
        )
        art.events_backfilled = True
        try:
            self._write_artifact(art, content)
        except Exception:
            # A half-written directory still reserves the slug, so a retry would be
            # refused. It is this call's own: the claim above found none, under the lock.
            try:
                self._rmtree(self._artifact_dir(slug))
            except FileNotFoundError:  # the write failed before it made the directory
                pass
            except Exception:
                logger.warning("could not clean up partial artifact %s", slug, exc_info=True)
            raise
        _note_created(self, now)
        if self._is_live_pointer(art):
            art.content_token = None
        logger.info("artifact created: slug=%s name=%s kind=%s", slug, name, kind)
    self._fire_change("upsert", slug)
    # After the write, so a failed create counts nothing. ``_validate_kind`` and
    # ``_validate_source`` restrict ``kind`` and ``source`` to closed sets.
    emit_counter(
        ARTIFACTS_CREATED,
        {"kind": kind, "source": source, "kind_auto": bool(kind_auto)},
    )
    # The "first widget" milestone. Best-effort and off the loop; never raises.
    milestones.record("widgets")
    return art


def create_image(
    self: ArtifactStore,
    *,
    name: str,
    image_bytes: bytes,
    mime: str,
    slug: str | None = None,
    source: str = "chat",
    session_key: str = "",
    auto_registered: bool = False,
    alt: str = "",
    original_filename: str = "",
    description: str = "",
    tags: list[str] | None = None,
    folder_id: str = "",
) -> Artifact:
    """Persist a raster image as a first-class ``kind="image"`` artifact.

    The bytes go in an ``asset.<ext>`` sidecar next to ``meta.json``;
    ``current.html`` stays empty. The directory shape and the slug/version/event
    machinery are the text store's own, and :meth:`delete`'s whole-directory
    ``_rmtree`` removes the sidecar too.

    ``mime`` must be one of the raster allowlist (:data:`_IMAGE_MIME_EXT`:
    png / jpeg / webp / gif). SVG is intentionally rejected — it is markup,
    belongs to ``kind="svg"``, and serving attacker-authored SVG as an image
    is an XSS vector. ``image_bytes`` must be non-empty and within
    :data:`MAX_CONTENT_BYTES`. The SHA-256 and (best-effort) pixel
    dimensions are recorded in :class:`ImageMetadata`.

    ``auto_registered=True`` marks the record machine-created (from a
    chat-emitted ``![](...)``), making it sweepable by
    :meth:`prune_auto_widgets` while unpinned — the same lifecycle as
    auto-registered widgets. Only :mod:`kiro_crew.image_artifacts` sets it.
    """
    if not isinstance(image_bytes, (bytes, bytearray)):
        raise ArtifactValidationError(
            f"image_bytes must be bytes, got {type(image_bytes).__name__}"
        )
    data = bytes(image_bytes)
    norm_mime = (mime or "").strip().lower()
    if norm_mime not in _IMAGE_MIME_EXT:
        raise ArtifactValidationError(
            f"unsupported image mime {mime!r}: must be one of {sorted(_IMAGE_MIME_EXT)}"
        )
    if not data:
        raise ArtifactValidationError("image bytes are empty")
    if len(data) > MAX_CONTENT_BYTES:
        raise ArtifactValidationError(f"image exceeds {MAX_CONTENT_BYTES} bytes ({len(data)})")
    name = _validate_name(name)
    source = _validate_source(source)
    description = _validate_description(description)
    tags_list = _validate_tags(tags)
    ext = _IMAGE_MIME_EXT[norm_mime]
    width, height = _sniff_image_dimensions(data, norm_mime)
    image_meta = ImageMetadata(
        mime=norm_mime,
        ext=ext,
        size_bytes=len(data),
        width=width,
        height=height,
        sha256=hashlib.sha256(data).hexdigest(),
        original_filename=str(original_filename or "")[: _rules.MAX_NAME_LEN],
        alt=str(alt or "")[: _rules.MAX_DESCRIPTION_LEN],
    )

    with self._lock:
        slug, collided_with = self._claim_slug(slug, name)

        now = _creation_stamp(self)
        art = Artifact(
            slug=slug,
            name=name,
            kind="image",
            source=source,
            description=description,
            tags=tags_list,
            version=1,
            created_at=now,
            updated_at=now,
            content="",  # image body lives in the asset sidecar, not here
            folder_id=folder_id or "",
            session_key=session_key[:256] if session_key else "",
            auto_registered=bool(auto_registered),
            version_kinds={"1": "image"},
            image=image_meta,
            slug_collided_with=collided_with,
        )
        self._append_event(
            art,
            type="created",
            by=source if source != "chat" else "agent",
            version=1,
        )
        art.events_backfilled = True
        try:
            self._write_image_artifact(art, data)
        except Exception:
            # A half-written directory still reserves the deterministic slug, so
            # every retry would raise ArtifactAlreadyExistsError. Roll the
            # reservation back, then re-raise the real failure.
            try:
                self._rmtree(self._artifact_dir(slug))
            except Exception:  # pragma: no cover — cleanup is best-effort
                logger.warning("could not clean up partial image artifact %s", slug)
            raise
        _note_created(self, now)
        logger.info(
            "image artifact created: slug=%s name=%s mime=%s bytes=%d",
            slug,
            name,
            norm_mime,
            len(data),
        )
    self._fire_change("upsert", slug)
    return art


def _reads_as_package(saved: bytes) -> bool:
    """Whether a version holding *saved* would read back as a dashboard package.
    Newlines are folded first, as ``_read_text`` folds them: the size cap counts them.
    The validator walks every value in Python and the store's lock is held here, so other
    JSON is turned away on its first character, its size or its ``kind``."""
    folded = saved.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if not folded.lstrip().startswith(b"{") or len(folded) > _dashboard.MAX_PACKAGE_BYTES:
        return False
    try:
        text = folded.decode("utf-8")
        if json.loads(text).get("kind") != _dashboard.DASHBOARD_KIND:
            return False
        _dashboard.parse_package(text)
    except (ArtifactValidationError, ValueError, RecursionError):
        return False
    return True


def _keep_unversioned_save(
    store: ArtifactStore, art: Artifact, snapshot_text: str | None = None
) -> None:
    """Version a save that the newest version lacks, before an agent's write replaces it.
    Caller holds *store*'s lock and persists *art*, whose kind may already be the new one.
    *snapshot_text*: a linked file's text this write versions; an equal save needs no other.
    Not for a dashboard package, whatever kind holds it: an ``edited`` version by ``user``
    can approve its page, and an agent may have written it."""
    kept = store._load_meta(art.slug)
    versions = store._artifact_dir(art.slug) / "versions"
    live = versions.parent / "current.html"
    if _dashboard.DASHBOARD_KIND in (kept.kind, art.kind) or not live.exists():
        return
    saved = store._read_bytes(live)
    if _source_link.holds_old_form(art):  # versioned as given, as in update()
        saved = _source_link.pending_save_text(store, art).encode("utf-8")
    if snapshot_text is not None and saved == snapshot_text.encode("utf-8"):
        return
    with contextlib.suppress(OSError):  # no such version, or not readable
        if store._read_bytes(versions / f"v{kept.version}.html") == saved:
            return
    if _reads_as_package(saved):
        return
    kept.version += 1
    store._write_bytes(versions / f"v{kept.version}.html", saved)
    kept.version_kinds[str(kept.version)] = kept.kind
    # By ``user`` for any text without a version, an agent's own too: that takes a write that
    # broke off or ``snapshot: false``, which no tool sends, and the text is kept, not lost.
    store._append_event(kept, type="edited", by="user", version=kept.version)
    store._write_meta(kept)
    art.version, art.version_kinds, art.events = kept.version, kept.version_kinds, kept.events


def update(
    self: ArtifactStore,
    slug: str,
    *,
    content: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    name: str | None = None,
    kind: str | None = None,
    webapp_metadata: "WebAppMetadata | None" = None,
    actor: str = "user",
    session_id: str | None = None,
    event_type: str | None = None,
    from_version: int | None = None,
    snapshot: bool = False,
    expected_token: str | None = None,
    snapshot_token: str | None = None,
    expected_kind: str | None = None,
    expect_created_at: str | None = None,
    refuse_if_linked: bool = False,
) -> Artifact:
    """Update an artifact in place. Content writes always update the live
    state (source_path on disk for file-backed artifacts, current.html
    for chat-backed). When ``snapshot`` is True the new state is also
    captured as a numbered version with a lifecycle event. When False
    (the default), the save is silent — the version dropdown stays the
    same and no event is emitted (explicit-snapshot
    model). An agent's write that replaces a save with no version versions it first.

    ``actor`` distinguishes lifecycle event types when a snapshot is
    taken: ``"user"`` (default) emits an ``edited`` event; ``"agent"``
    emits ``iterated``. ``session_id`` is captured on the event so the
    activity timeline can deep-link back to the originating chat.

    ``event_type`` overrides the actor-based default — used by the
    revert flow to mark events as ``reverted`` even though the actor is
    ``user``. Must be in :data:`ALLOWED_EVENT_TYPES` if provided.
    ``from_version`` is recorded on ``reverted`` events so the timeline
    can show "Reverted to vN".

    ``expected_token`` makes a content write conditional: it is the
    ``content_token`` a prior ``get()`` returned, and when the stored token
    differs the write raises :class:`ArtifactConflictError` and changes
    nothing. A change written to current.html outside this store is not
    detected. Omitted, the write is last-write-wins. It applies to
    store-backed artifacts only; a live file-backed artifact serves no token
    and ignores it, because its content is owned by the source file.

    ``snapshot_token`` is the ``content_token`` of the read a request-driven
    caller authorized against, carried for EVERY write it makes rather than only
    the ones it classified. It exists because a dashboard package may never be
    written against a snapshot that has moved on, and that is decided here --
    against the record as this lock finds it -- not by what the caller saw.

    ``expect_created_at`` names the artifact GENERATION the caller decided to
    change, as it does for :meth:`ArtifactStore.delete`: when the slug now holds
    another one (deleted and made again meanwhile), this raises
    :class:`ArtifactReplacedError` and writes nothing.

    ``refuse_if_linked`` raises :class:`ArtifactConflictError` and writes nothing
    when the artifact is a live file-backed one, where ``expected_token`` is
    ignored: for a caller whose token must never lead to a write of the file.
    """
    slug = _validate_slug(slug)
    for label, value in (
        ("expected_token", expected_token),
        ("snapshot_token", snapshot_token),
    ):
        if value is not None and not (isinstance(value, str) and _TOKEN_RE.fullmatch(value)):
            raise ArtifactValidationError(
                f"{label} must be the 64-character hex content_token from a prior read"
            )
    with self._lock:
        art = self._load_meta(slug)
        if expected_kind is not None and art.kind != expected_kind:
            # Under the lock that writes: the caller authorized its write against a
            # record of this kind, and one converted since is not written.
            raise ArtifactConflictError(
                f"artifact {slug!r} is no longer a {expected_kind}; nothing was written",
                current_token=art.content_token or "",
            )
        if expect_created_at is not None and art.created_at != expect_created_at:
            raise ArtifactReplacedError(
                f"artifact {slug} was created at {art.created_at!r}, not "
                f"{expect_created_at!r}: the artifact under this slug was replaced, "
                "so nothing was written"
            )
        # CONTENT IS NOT THE ONLY THING WORTH FENCING, for one kind.
        #
        # A content write is guarded because it replaces bytes. A metadata-only
        # write is deliberately NOT, because a rename or a pin flip must never
        # become a conflict the person never caused -- the editor's autosave and
        # every tag edit depend on last-write-wins.
        #
        # A dashboard package is the exception, and it gets ONE rule, stated on
        # the record THIS LOCK LOADED:
        #
        #   a record whose CURRENT kind is `dashboard` is never written without a
        #   matching snapshot token, and an ABSENT token is a REFUSAL.
        #
        # WHY IT LIVES HERE AND NOWHERE ELSE. Every caller authorizes against a
        # snapshot it read a moment earlier, so every caller's judgement is of a
        # record that may already have moved. Three rounds of fixing that in the
        # caller, each scoped by what the caller had classified, each time left the
        # race in the case it had not: an event type it did not count, then a
        # content-less `kind` PATCH, then a read that found prose or nothing and so
        # sent no token at all -- which rewrote both the kind AND the bytes of
        # whatever the slug held by then. A time-of-check guard in the caller
        # cannot close a time-of-use hole here. This is the time of use.
        #
        # FAIL CLOSED ON ABSENT too, not only on a mismatch. A
        # caller repeatedly PATCHing a predictable empty slug spends most of its
        # time inside the read-to-write gap, so an owner creating a dashboard there
        # lands in it often, with nothing else having to line up. And `dashboard` is
        # not a user-selectable kind, so nothing puts the kind back without a human.
        #
        # SCOPED BY THE STORED KIND, never the submitted one. What makes a write
        # dangerous is what the slug HOLDS: the dangerous PATCH submits
        # `kind="markdown"`, so reading the submitted value would let exactly the
        # write this guards against escape the guard.
        #
        # SCOPED TO WRITES THAT CAN TAKE THE PAGE AWAY -- its `kind`, its bytes, or
        # any write whose caller named a snapshot. A rename or a tag edit that names
        # none keeps last-write-wins: `publish_sync` asks for a snapshot bump and the
        # deploy route writes `webapp_metadata`, neither can move a page to another
        # owner, and neither reads the record first.
        live_pointer = self._is_live_pointer(art)
        if refuse_if_linked and live_pointer:
            raise ArtifactConflictError(
                f"artifact {slug!r} is linked to a file; nothing was written", current_token=""
            )
        dashboard_fence = (
            not live_pointer
            and art.kind == _dashboard.DASHBOARD_KIND
            and (kind is not None or content is not None or snapshot_token is not None)
        )
        if dashboard_fence:
            self._ensure_content_token_locked(art)
            assert art.content_token is not None
            authorized = snapshot_token or expected_token
            if authorized is None:
                raise ArtifactConflictError(
                    f"artifact {slug!r} holds a dashboard package, which is never "
                    "written without the content_token of the read it was authorized "
                    "against; nothing was written -- refetch and re-base",
                    current_token=art.content_token,
                )
            if not _hmac.compare_digest(art.content_token, authorized):
                raise ArtifactConflictError(
                    f"artifact {slug!r} changed since it was read; refetch and re-base",
                    current_token=art.content_token,
                )
        # The caller's own compare-and-set is a separate check, run for every kind.
        # The fence above asks whether the write names the record it lands on, which
        # a caller can always answer with a fresh read. ``expected_token`` asks
        # whether the record still holds what THAT client last saw, so a stale tab
        # cannot overwrite a newer layout unreported (an agent and an open tab often
        # edit one dashboard). Both run, independently.
        if expected_token is not None and not live_pointer and content is not None:
            self._ensure_content_token_locked(art)
            assert art.content_token is not None
            if not _hmac.compare_digest(art.content_token, expected_token):
                raise ArtifactConflictError(
                    f"artifact {slug!r} changed since it was read; refetch and re-base",
                    current_token=art.content_token,
                )
        # Before anything is written: new content for a live pointer replaces the
        # whole file, so a file past the read cap is refused here, under the lock.
        # A pending mirror's write-back is a compare-and-swap on a capped read, which
        # refuses a file past the cap and keeps the save as the artifact's own copy.
        if content is not None and live_pointer and not art.source_mirror_pending:
            refuse_source_over_cap(self, art.source_path, art.source_root)
        changed_content = False
        # True when this call READ art.content off source_path (snapshot path), so
        # it must not be written back; see the snapshot branch below.
        snapshot_derived = False
        name_changed = False
        kind_changed = False
        rotate_for_kind = False
        if content is not None:
            content = _validate_content(content)
            changed_content = True
            art.content = content
        if description is not None:
            art.description = _validate_description(description)
        if tags is not None:
            art.tags = _validate_tags(tags)
        if name is not None:
            new_name = _validate_name(name)
            name_changed = new_name != art.name
            art.name = new_name
        if kind is not None:
            # Render kind may change on a pull (a widget's upstream bytes are an
            # already-wrapped document → ``html``). A kind change alone does not
            # bump the version; the snapshot branch records the per-version kind.
            new_kind = _validate_kind(kind)
            kind_changed = new_kind != art.kind
            # A masked canvas autosave made before the change must not land on the
            # new kind unmerged: a kind-only change away from a canvas rotates the
            # token (after validation, below) so that save answers 409. Other kinds
            # keep theirs, so an editor that changes its own document's type still
            # saves with its token.
            rotate_for_kind = kind_changed and content is None and art.kind == "canvas"
            art.kind = new_kind
            # An explicit kind stops re-detection from content on later saves.
            art.kind_auto = False
        if webapp_metadata is not None:
            art.webapp_metadata = webapp_metadata
        # The dashboard write gate. ``art.kind`` is final by here, so this
        # one block governs every update that lands on a dashboard artifact
        # -- the dashboard tool path, the browser PATCH and a plain
        # ``artifact_update`` all arrive through this method -- and decides
        # three things the generic path cannot:
        #
        # 1. the content is a valid package, stored canonically;
        # 2. a REVERT restores layout only: ``revert_package`` keeps the
        #    LIVE ``bound_to`` so rolling back past a rebind cannot hand
        #    this page to the crewmate the stale binding names (values need
        #    no handling -- they were never in the package);
        # 3. the version. A dashboard snapshots exactly when the layout
        #    changed, overriding the caller's ``snapshot`` either way: an
        #    MCP write defaults it to True and would version every
        #    no-op recompose, while a browser write defaults it to False
        #    and would leave a real layout change with no history to
        #    revert to.
        if art.kind == _dashboard.DASHBOARD_KIND:
            # A dashboard is store-owned, and ``create`` already refuses a
            # ``source_path`` for that reason. The same has to hold on the
            # way IN to the kind: converting an artifact that keeps a live
            # file pointer would leave a dashboard whose bytes are re-read
            # from a file outside the store on every get, so the package a
            # page renders is one nothing validated -- and a revert would
            # then write the binding it recovered into that outside file.
            if kind_changed and art.source_path and not art.source_copy_only:
                raise ArtifactValidationError(
                    "switching an artifact to kind='dashboard' cannot keep a live "
                    "source_path: a dashboard package is store-owned, so clear the "
                    "pointer in the same write"
                )
            if content is None:
                if kind_changed:
                    raise ArtifactValidationError(
                        "switching an artifact to kind='dashboard' needs the package "
                        "content in the same write: there is nothing valid to store"
                    )
                # No content, so no layout change, so no version -- this
                # also disarms the explicit-Snapshot path below, which would
                # otherwise re-version the live package unchanged.
                snapshot = False
                # That path is also where a snapshot-only update loads the live
                # bytes, so load them here. Otherwise a caller that asked for a
                # snapshot reads ``art.content`` as empty, and an auto-sync
                # publisher uploads that emptiness over a live dashboard. The
                # version count still does not move.
                art.content = self._read_text(self._artifact_dir(slug) / "current.html")
            else:
                stored_package = self._read_text(self._artifact_dir(slug) / "current.html")
                if event_type == "reverted":
                    content = _dashboard.revert_package(stored_package, content)
                else:
                    content = _dashboard.canonical_package_content(content)
                art.content = content
                snapshot = _dashboard.layout_changed(stored_package, content)
        # Validate ``event_type`` here: the effective ``snapshot`` flag is settled
        # (a dashboard layout change forces it on) and nothing is written yet. A
        # rejected request must change nothing, and everything below writes (the
        # content token, ``current.html``, the comment anchors), so a refusal from
        # the version block would answer 400 for a write that already landed.
        # Checked on every update, not only versioned ones. ``None`` means "decide
        # from the actor" and passes through.
        if event_type is not None and event_type not in _records.ALLOWED_EVENT_TYPES:
            raise ArtifactValidationError(
                f"invalid event type {event_type!r}: "
                f"must be one of {sorted(_records.ALLOWED_EVENT_TYPES)}"
            )
        # ``from_version`` is checked before the first write too. It names the
        # version a revert copied from, so it must be an int (never a bool) in
        # 1..art.version, or the timeline would show "Reverted to v999".
        if from_version is not None and (
            isinstance(from_version, bool)
            or not isinstance(from_version, int)
            or not 1 <= from_version <= art.version
        ):
            # A number is echoed; anything else only by its TYPE. A caller may
            # send any string here, and a 400 must not echo a credential-shaped
            # one back to the client.
            got = (
                str(from_version)
                if isinstance(from_version, int) and not isinstance(from_version, bool)
                else f"a {type(from_version).__name__}"
            )
            raise ArtifactValidationError(
                f"from_version must be an integer from 1 to {art.version}; got {got}"
            )
        if rotate_for_kind:
            art.content_token = self._rotate_content_token_locked(slug)
        art.updated_at = _now_iso()

        # Snapshot with no new content: capture the live state (after silent saves,
        # or after a file-backed source changed outside). Read it the way get()
        # does, then fall through to the changed_content branch, which writes
        # current.html, source_path and the version snapshot.
        if snapshot and not changed_content:
            # A copy owns its bytes: re-reading the original here would
            # overwrite the user's edits with the source file's content.
            # A pending mirror means the file still holds the text this save
            # replaced: snapshot the store's copy and retry the mirror with it.
            mirror_pending = art.source_mirror_pending and not art.source_copy_only
            if art.source_path and not art.source_copy_only and not mirror_pending:
                live = self._try_read_source_path(art.source_path, art.source_root)
                if live is not None:
                    if actor == "agent":
                        # The file may have changed since a page save: that text is only here.
                        _keep_unversioned_save(self, art, live)
                    art.content = live
                    # The file's text replaces the store's copy below. Without a new
                    # token, one read before the link would match again once the link
                    # is cleared, and its save would overwrite this text.
                    art.content_token = self._rotate_content_token_locked(slug)
                else:
                    # Same dead-pointer flag as get(): a snapshot taken off
                    # the fallback must not look like it captured live state.
                    art.source_missing = True
                    art.content = self._read_text(self._artifact_dir(slug) / "current.html")
            elif mirror_pending:
                art.content = _source_link.pending_save_text(self, art)
            else:
                art.content = self._read_text(self._artifact_dir(slug) / "current.html")
            changed_content = True  # treat as a change for the snapshot path
            # This content came FROM disk, so never mirror it back: the live read
            # is bounded at MAX_CONTENT_BYTES, so a larger source yields a PREFIX,
            # and writing that back would truncate the user's file.
            snapshot_derived = not mirror_pending

        old_form = False  # the save is stored in an earlier store's form (write_save_text)
        if changed_content:
            # Update the live state: current.html, plus source_path for file-backed
            # artifacts (so MarkdownPanel and the artifact viewer stay in sync).
            # Use art.content, not ``content``: the snapshot path sets art.content
            # from disk without setting ``content``.
            live_content = art.content or ""
            # Settle an auto-assigned kind: the first save that makes a blank
            # document recognizably JSON or SVG re-types it for the right renderer.
            # Detection returns only an editable kind, or None, so it can neither
            # strand the editor nor flap on a mid-edit syntax error. An explicit
            # ``kind`` on this call already cleared ``kind_auto``.
            if art.kind_auto:
                detected = detect_editor_kind(live_content)
                if detected and detected != art.kind:
                    logger.info(
                        "artifact kind auto-detected: slug=%s %s->%s",
                        slug,
                        art.kind,
                        detected,
                    )
                    art.kind = detected
            prev = self._artifact_dir(slug) / "current.html"
            if content is not None:
                if actor == "agent":
                    # Also when the agent sends the saved text unchanged: two equal versions
                    # are accepted, so the user's save always has one of its own. Each counts
                    # toward the cap.
                    _keep_unversioned_save(self, art)
                art.content_token = self._rotate_content_token_locked(slug)
            prior = _source_link.pending_save_text(self, art) if art.source_mirror_pending else None
            old_form = _source_link.write_save_text(self, art, live_content)
            # Never mirror back for a copy — editing it must not rewrite
            # the user's original file — and never for content this call
            # just READ off that same file (see snapshot_derived above).
            # The outcome (written, pending on a busy file, or demoted to a copy
            # on a refusal) is persisted below with the rest of the metadata.
            if art.source_path and not art.source_copy_only and not snapshot_derived:
                _source_link.mirror_to_source(self, art, live_content, prior)
            # Re-validate comment anchors: a thread whose quoted text is gone is
            # flagged orphaned, and restored if the text comes back (e.g. a revert).
            # Every content write passes through here.
            self._rescan_comment_anchors_locked(slug, live_content)

            if snapshot:
                # ``event_type`` was validated before this write's first side effect.
                art.version += 1
                if old_form:
                    # current.html in the earlier store's form reads back with each CRLF
                    # break twice, so this version is written from the text as given:
                    # the bytes a copy of current.html holds when it is not in that form.
                    self._write_text(
                        self._artifact_dir(slug) / "versions" / f"v{art.version}.html",
                        live_content,
                    )
                else:
                    self._snapshot_version(slug, art.version, prev)
                # The per-version render kind lets a revert restore widget vs html.
                # A ``reverted`` save carries no ``kind``, so restore the one
                # recorded for ``from_version``. A dashboard or webapp kind is
                # never restored or left this way: their write gates above ran
                # against the current kind, so a revert would skip them.
                if event_type == "reverted" and from_version is not None:
                    _reverted_kind = art.version_kinds.get(str(from_version))
                    _gated = {_dashboard.DASHBOARD_KIND, "webapp"}
                    if (
                        _reverted_kind is not None
                        and _reverted_kind not in _gated
                        and art.kind not in _gated
                    ):
                        art.kind = _reverted_kind
                art.version_kinds[str(art.version)] = art.kind
                # Caller's event_type wins (revert uses 'reverted'); otherwise
                # agent → iterated, user → edited.
                if event_type is not None:
                    resolved_event_type = event_type
                elif actor == "agent":
                    resolved_event_type = "iterated"
                else:
                    resolved_event_type = "edited"
                self._append_event(
                    art,
                    type=resolved_event_type,
                    by=actor,
                    session_id=session_id,
                    version=art.version,
                    from_version=from_version,
                )

        # Trim version_kinds keys of pruned versions, in step with version-file
        # pruning, so meta.json stays bounded on long-lived artifacts.
        if len(art.version_kinds) > MAX_VERSIONS:
            cutoff = art.version - MAX_VERSIONS
            art.version_kinds = {
                k: v
                for k, v in art.version_kinds.items()
                if k.isascii() and k.isdigit() and len(k) <= 12 and int(k) > cutoff
            }
        self._write_meta(art)
        if old_form:
            # Once the record above has no stamp, the copy can hold the save as given.
            _source_link.rewrite_ended_hold(self, art, art.content or "")
        if self._is_live_pointer(art):
            art.content_token = None
        self._prune_versions(slug)
        logger.info(
            "artifact updated: slug=%s version=%s changed_content=%s snapshot=%s",
            slug,
            art.version,
            changed_content,
            snapshot,
        )
        fire_upsert = changed_content or kind_changed
        fire_rename = name_changed and not fire_upsert
    # A content or KIND change re-ingests (Knowledge eligibility is keyed on kind,
    # so markdown → svg must not leave obsolete chunks searchable; the listener
    # decides re-ingest or remove). A rename only refreshes the KB group label;
    # description/tag edits fire nothing. Fired outside the lock so the listener
    # may call get().
    if fire_upsert:
        self._fire_change("upsert", slug)
    elif fire_rename:
        self._fire_change("rename", slug)
    return art


def settle_blank(
    self: ArtifactStore,
    slug: str,
    *,
    untitled_name: str,
    draft: str = "",
    allow_delete: bool = True,
) -> str:
    """Atomically resolve a just-created blank document that is being left.

    The library's "New artifact" action creates a document empty and opens it.
    When the user navigates away, one of three things should happen — keep it
    (they invested something), save the draft still sitting in the editor, or
    delete the empty shell they abandoned. This decides which, and acts, in a
    SINGLE lock acquisition.

    Deciding client-side leaves a window between the read and the write, and a
    save landing there from a popout window or an agent gets overwritten or
    deleted. :meth:`prune_auto_widgets` resolves the same hazard the same way:
    re-check and act without letting go of the lock.

    "Untouched" means untouched on every axis the record can report:

    * still at version 1 — a snapshot is history worth keeping even if the live
      body was emptied again afterwards;
    * still carrying the caller's untitled placeholder as its name;
    * empty content;
    * no tags, no description;
    * not filed, not starred, not published, not a fork;
    * no ``comments.json`` sidecar. Comments are written WITHOUT touching
      ``meta.json``, so they are invisible to every field above — the same
      reason :meth:`_is_sweepable_auto_widget` stats that file separately.

    The two questions are answered INDEPENDENTLY, and that matters:

    * *Should the draft be written?* Only that the stored content is still
      empty. Nothing else. A document can be renamed, tagged or filed and
      still be holding the user's first paragraph in an editor buffer that was
      never saved — refusing to write it because the name changed loses their
      typing.
    * *Should the shell be deleted?* Only when it is untouched on EVERY axis
      AND there is no draft AND the caller permits it. ``allow_delete=False``
      is how a client says "I have issued writes you may not have applied
      yet": it cannot make deletion safe, but it does not prevent the rescue.

    Returns what it did: ``"saved"`` (``draft`` became the content), ``"kept"``
    (left exactly as it was), or ``"deleted"``.
    """
    slug = _validate_slug(slug)
    draft = _validate_content(draft)
    with self._lock:
        art = self._load_meta(slug)
        live_empty = self._read_text(self._artifact_dir(slug) / "current.html") == ""
        if draft.strip() and live_empty:
            self._write_settled_draft(art, draft)
            outcome = "saved"
        else:
            outcome = ""
        pristine = outcome == "" and (
            allow_delete
            and art.version == 1
            and art.name == untitled_name
            and not art.description
            and not art.tags
            and not art.folder_id
            and not art.pinned
            and art.publication is None
            and art.fork_metadata is None
            and not (self._artifact_dir(slug) / "comments.json").exists()
            and live_empty
        )
        if outcome == "":
            if not pristine:
                return "kept"
            self._rmtree(self._artifact_dir(slug))
            outcome = "deleted"
        logger.info("blank artifact settled: slug=%s outcome=%s", slug, outcome)
    # Fired outside the lock so a listener is free to call back into get().
    self._fire_change("upsert" if outcome == "saved" else "delete", slug)
    return outcome


def _write_settled_draft(self: ArtifactStore, art: Artifact, draft: str) -> None:
    """Persist an unsaved editor buffer as the document's first content.

    The caller must hold ``self._lock`` and must have just confirmed that the
    stored content is empty — that confirmation is what makes this safe, since
    there is nothing to overwrite and therefore no concurrent save to lose.
    Metadata is preserved untouched: the user may well have named or tagged the
    document before typing, and this is a content write, not a reset.
    """
    art.content_token = self._rotate_content_token_locked(art.slug)
    _source_link.write_save_text(self, art, draft)
    art.content = draft
    # A settled draft is the first content, so it gets an ordinary save's kind
    # detection (JSON typed into a blank must not render as markdown). Gated on
    # ``kind_auto`` so a kind the user picked explicitly wins.
    if art.kind_auto:
        detected = detect_editor_kind(draft)
        if detected and detected != art.kind:
            art.kind = detected
            art.version_kinds[str(art.version)] = detected
    art.updated_at = _now_iso()
    self._write_meta(art)
