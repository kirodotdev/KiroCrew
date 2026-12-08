"""The ``comments.json`` sidecar of an ``ArtifactStore`` artifact.

Comment CRUD, the provider merge, the anchor rescan after a content write and the
comment lifecycle events, all under the store lock; the thread rules themselves are
:mod:`kiro_crew.artifact_store.comments`.

Each function here is an ``ArtifactStore`` method: the class binds it by name, so it
reads the store's own state on the instance, and a patch of the method on the class or
on an instance reaches every caller.

Instance fields read: ``_lock`` and ``_MUTABLE_COMMENT_FIELDS`` (a class attribute).
Instance fields written: none.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from typing import List as _List

from kiro_crew.artifact_store import comments as _threads
from kiro_crew.artifact_store import records as _records
from kiro_crew.artifact_store.model import (
    ArtifactComment,
    ArtifactError,
    ArtifactReplacedError,
    CommentParentNotFoundError,
    CommentsFullError,
)
from kiro_crew.artifact_store.rules import _validate_slug
from kiro_crew.artifacts_disk import MAX_COMMENTS_PER_ARTIFACT, _now_iso

if TYPE_CHECKING:
    from kiro_crew.artifacts import ArtifactStore

#: The store's own logger, shared with :mod:`kiro_crew.artifacts`, so a log filter or
#: capture keyed on that name sees this code's records.
logger = logging.getLogger("kiro_crew.artifacts")


def _check_generation_locked(store: ArtifactStore, slug: str, expect_created_at: str) -> None:
    """Raise unless *slug* still holds the artifact created at *expect_created_at*.

    MUST be called with ``store._lock`` held. A missing artifact raises
    :class:`ArtifactNotFoundError`; one deleted and made again under the slug has
    another ``created_at`` and raises :class:`ArtifactReplacedError`.
    """
    meta = store._load_meta(slug)
    if meta.created_at != expect_created_at:
        raise ArtifactReplacedError(
            f"artifact {slug} was created at {meta.created_at!r}, not "
            f"{expect_created_at!r}: the artifact under this slug was replaced"
        )


def list_comments(
    self: ArtifactStore, slug: str, *, expect_created_at: str | None = None
) -> _List["ArtifactComment"]:
    """Load all comments for an artifact from comments.json sidecar.

    ``expect_created_at`` names the artifact GENERATION the caller judged, as it
    does for :meth:`ArtifactStore.update`: under the same lock, a slug that now holds
    another one, or none, raises instead of returning that one's comments.
    """
    slug = _validate_slug(slug)
    with self._lock:
        if expect_created_at is not None:
            _check_generation_locked(self, slug, expect_created_at)
        return self._load_comments(slug)


def add_comment(
    self: ArtifactStore,
    slug: str,
    comment: "ArtifactComment",
    *,
    expect_created_at: str | None = None,
) -> "ArtifactComment":
    """Persist a new comment to the sidecar store.

    Bounded at :data:`MAX_COMMENTS_PER_ARTIFACT` (FIFO). When appending would
    exceed the cap, the OLDEST thread roots (and their replies) are dropped
    as whole threads — never orphaning a reply — until the list fits. The
    just-added comment is always kept.

    ``expect_created_at`` names the artifact GENERATION the caller judged: under
    the same lock, a slug that now holds another one, or none, raises and writes
    nothing. With it, a reply (``parent_id`` set) is written only while its parent
    is still in the list, and hangs on that parent's thread root, taking its id as
    ``parent_id`` and ``thread_id`` and its status, read under this lock; a parent gone meanwhile raises :class:`CommentParentNotFoundError`.

    A comment carrying ``created_by_grant`` (an app's) never pushes out one without
    that grant: past the cap, the oldest of that grant's own go, each with its
    replies only when they are all its own too
    (:func:`kiro_crew.artifact_store.comments.oldest_own_unit`), and when none can go
    this raises :class:`CommentsFullError` and writes nothing.
    """
    slug = _validate_slug(slug)
    with self._lock:
        if expect_created_at is not None:
            _check_generation_locked(self, slug, expect_created_at)
        comments = self._load_comments(slug)
        if expect_created_at is not None and comment.parent_id:
            parent = next((c for c in comments if c.id == comment.parent_id), None)
            if parent is None:
                raise CommentParentNotFoundError(f"parent comment not found: {comment.parent_id}")
            # Threads are one level deep, and the sidebar shows a root's direct
            # replies only: a reply to a reply hangs on that thread's root.
            root_id = parent.thread_id or parent.id
            root = next((c for c in comments if c.id == root_id), parent)
            comment.parent_id = root.id
            comment.thread_id = root.id
            comment.status = root.status
        comments.append(comment)
        if comment.created_by_grant:
            # An app's comment pushes out only that app's own older ones: never one
            # a person, an agent or a provider wrote. None of its own can go: refused.
            while len(comments) > MAX_COMMENTS_PER_ARTIFACT:
                drop = _threads.oldest_own_unit(
                    comments, grant=comment.created_by_grant, keep_id=comment.id
                )
                if drop is None:
                    raise CommentsFullError(
                        f"artifact {slug} holds {MAX_COMMENTS_PER_ARTIFACT} comments "
                        "and none of this app's own can make room"
                    )
                comments = [c for c in comments if c.id not in drop]
        elif len(comments) > MAX_COMMENTS_PER_ARTIFACT:
            comments = _threads.prune_oldest_threads(
                comments, keep_id=comment.id, cap=MAX_COMMENTS_PER_ARTIFACT
            )
        self._write_comments(slug, comments)
        return comment


def update_comment(
    self: ArtifactStore, slug: str, comment_id: str, **fields: Any
) -> "ArtifactComment | None":
    """Patch fields on an existing comment. Returns updated or None.

    Only fields in :data:`_MUTABLE_COMMENT_FIELDS` may be set; an unknown or
    disallowed field name raises :class:`ArtifactError` rather than silently
    writing it (consistent with ``update_publication`` /
    ``update_fork_metadata``).
    """
    slug = _validate_slug(slug)
    with self._lock:
        comments = self._load_comments(slug)
        for c in comments:
            if c.id == comment_id:
                for k, v in fields.items():
                    if k not in self._MUTABLE_COMMENT_FIELDS:
                        raise ArtifactError(f"comment field {k!r} is not patchable")
                    setattr(c, k, v)
                c.updated_at = _now_iso()
                self._write_comments(slug, comments)
                return c
        return None


def delete_comment(self: ArtifactStore, slug: str, comment_id: str) -> bool:
    """Remove a comment from the sidecar store. Returns True if found.

    Deleting a thread ROOT cascades to its replies: threads are one level
    deep and replies carry the root's id as their ``thread_id``, so a parent
    delete removes the whole thread rather than orphaning the children into
    top-level comments. Deleting a reply removes only that reply.
    """
    slug = _validate_slug(slug)
    with self._lock:
        comments = self._load_comments(slug)
        before = len(comments)
        comments = _threads.remove_comment(comments, comment_id)
        if len(comments) < before:
            self._write_comments(slug, comments)
            return True
        return False


def merge_remote_comments(
    self: ArtifactStore, slug: str, provider: str, remote_comments: _List["ArtifactComment"]
) -> _List["ArtifactComment"]:
    """Reconcile remote (provider) comments into the local mirror.

    The provider is authoritative for its own comments. This:
      * drops local mirrors that came back tombstoned (``deleted``) — so a
        comment deleted on the remote disappears locally;
      * syncs mutable fields (status/body/author) of changed provider
        comments — so an inbound resolve/edit is reflected;
      * adds newly-seen provider comments;
      * leaves local comments (``origin == "local"``) untouched, and keeps
        provider comments absent from this fetch (avoids wiping on a
        transient/paginated empty — real deletes return as tombstones).
    """
    slug = _validate_slug(slug)
    with self._lock:
        existing = self._load_comments(slug)
        result, changed = _threads.merge_remote(existing, remote_comments)
        if changed:
            self._write_comments(slug, result)
            return result
        return existing


def _rescan_comment_anchors_locked(self: ArtifactStore, slug: str, content: str) -> None:
    """Re-validate every anchored comment against ``content`` and flip
    ``anchor_orphaned`` accordingly. MUST be called with ``self._lock``
    held (``update()`` calls it from inside its locked content-write
    branch; the lock is non-reentrant so this cannot go through the
    public ``list_comments``/``update_comment`` wrappers).

    The matching rule is :func:`kiro_crew.artifact_store.comments.rescan_anchors`'s.
    Tolerant — an anchor-rescan failure must never break the content write it
    piggybacks on.
    """
    try:
        comments = self._load_comments(slug)
        if _threads.rescan_anchors(comments, content, clock=_now_iso):
            self._write_comments(slug, comments)
    except Exception:  # pragma: no cover — best-effort side scan
        logger.warning("comment anchor rescan failed for %s", slug, exc_info=True)


def record_comment_event(
    self: ArtifactStore,
    slug: str,
    *,
    action: str,
    by: str = "user",
    session_id: str | None = None,
    comment_snippet: str | None = None,
    reason: str | None = None,
) -> None:
    """Append a ``comment`` lifecycle event to ``slug``'s activity log.

    ``action`` says what happened to the comment (``deleted`` /
    ``reviewed`` / ``resolved``); ``comment_snippet`` is a short excerpt
    of the affected comment body so the timeline entry is readable
    without the (possibly deleted) comment; ``reason`` carries the
    agent's one-line justification on deletes. Tolerant — a timeline
    failure must never break the comment operation it annotates.
    """
    try:
        with self._lock:
            meta = self._load_meta(slug)
            metadata: dict[str, Any] = {"action": action}
            if comment_snippet:
                metadata["comment_snippet"] = comment_snippet
            if reason:
                metadata["reason"] = reason
            self._append_event(
                meta,
                type="comment",
                by=by,
                session_id=session_id,
                version=meta.version,
                metadata=metadata,
            )
            self._write_meta(meta)
    except Exception:  # pragma: no cover — timeline is best-effort
        logger.warning("comment event append failed for %s", slug, exc_info=True)


def _load_comments(self: ArtifactStore, slug: str) -> _List["ArtifactComment"]:
    """Load comments.json sidecar (tolerant — missing file = empty).

    ``ValueError`` covers both ``JSONDecodeError`` and ``UnicodeDecodeError``, so a
    sidecar that is not valid JSON or not valid UTF-8 also reads as empty.
    """
    path = self._artifact_dir(slug) / "comments.json"
    if not path.exists():
        return []
    try:
        raw_list = json.loads(self._read_text(path))
    except (ValueError, ArtifactError):
        return []
    return _records.decode_comments(raw_list)


def _write_comments(self: ArtifactStore, slug: str, comments: _List["ArtifactComment"]) -> None:
    """Persist comments list to comments.json sidecar."""
    path = self._artifact_dir(slug) / "comments.json"
    self._write_text(path, _records.encode_comments(comments))
