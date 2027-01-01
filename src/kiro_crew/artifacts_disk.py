"""How an ``ArtifactStore`` keeps its artifacts on disk.

The directory layout (slug to directory, claiming a new slug), the store's fenced,
descriptor-pinned and durable file IO (``_read_text`` / ``_write_text`` /
``_read_bytes`` / ``_write_bytes`` and the primitives under them), the
``meta.json`` / version / image-asset writes, the lifecycle event append, version
listing and pruning, the ``meta.json`` scan and the pinned ``rmtree``; and the values
those writes apply: the retention caps, the clock, the content token and the content
check.

Each function here whose first parameter is ``self`` is an ``ArtifactStore`` method:
the class binds it by name, so it reads the store's own state on the instance, and a
patch of the method on the class or on an instance reaches every caller. The
module-level names are re-exported by :mod:`kiro_crew.artifacts`, which is where
callers import and patch them.

Instance fields read: ``_root``, ``_lock`` and ``_owner_only``.
Instance fields written: none.
"""

from __future__ import annotations

import errno as _errno
import io
import json
import logging
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator
from typing import List as _List

from kiro_crew import atomic_write, hooks, pinned_fs, platform_compat
from kiro_crew.artifact_store import records as _records
from kiro_crew.artifact_store.model import (
    Artifact,
    ArtifactAlreadyExistsError,
    ArtifactError,
    ArtifactNotFoundError,
    ArtifactValidationError,
)
from kiro_crew.artifact_store.rules import _validate_slug, slugify
from kiro_crew.bounded_read import bounded_read
from kiro_crew.constants import ARTIFACT_MAX_CONTENT_BYTES, WINDOWS_DEVICE_STEMS
from kiro_crew.owner_only_files import GROUP_OTHER_BITS as _GROUP_OTHER_BITS
from kiro_crew.owner_only_files import mkdirs_owner_only as _mkdirs_owner_only
from kiro_crew.owner_only_files import owner_only_opener as _owner_only_opener
from kiro_crew.security import (
    canonical_path_refusal,
    is_sensitive_canonical_path,
    is_unverifiable_path_refusal,
)

if TYPE_CHECKING:
    from kiro_crew.artifacts import ArtifactStore

#: The store's own logger, shared with :mod:`kiro_crew.artifacts`, so a log filter or
#: capture keyed on that name sees this code's records.
logger = logging.getLogger("kiro_crew.artifacts")


#: Maximum number of versions retained per artifact; older ones are pruned.
MAX_VERSIONS = 50

#: Maximum size of an artifact's content blob, in bytes. Cloned or pulled remote
#: artifacts (rich HTML reports, CSVs) often exceed 1 MiB, so the cap is large
#: enough for them while still refusing unbounded content. Defined in the leaf
#: ``constants.ARTIFACT_MAX_CONTENT_BYTES`` so ``validation.ARTIFACT_CONTENT_MAX``
#: (the MCP tool-arg cap) reads the same value without importing this module.
MAX_CONTENT_BYTES = ARTIFACT_MAX_CONTENT_BYTES


class ArtifactFileHeldError(ArtifactError, PermissionError):
    """A store write whose rename another program's handle kept refusing.

    Still a :class:`PermissionError`, so a caller that falls back on an ``OSError``
    from a store write (serving an artifact without a content token) keeps doing so.
    """


#: Retention cap for auto-registered widget artifacts (see
#: :mod:`kiro_crew.widget_artifacts`). Every chat-emitted ``<mcwidget>`` becomes an
#: artifact, so without a cap they pile up and every listing scans them all. Past
#: this many, the oldest still-unpinned ones are deleted; pinning exempts one.
MAX_AUTO_WIDGET_ARTIFACTS = 200

#: Maximum number of comments retained per artifact (FIFO, like versions/events).
#: ``add_comment`` does load->append->rewrite of the whole comments.json, so an
#: unbounded agent loop (``artifact_post_comment``) would be O(N^2) I/O and grow
#: the sidecar without limit. When the cap is exceeded the OLDEST full thread(s)
#: are dropped (a thread root + its replies together), never a reply orphaned.
MAX_COMMENTS_PER_ARTIFACT = 500

#: Max lifecycle events retained per artifact (FIFO). At ~150 bytes per event this
#: keeps the events in meta.json to about 75KB.
MAX_EVENTS_PER_ARTIFACT = 500

_VERSION_FILE_RE = re.compile(r"v([0-9]+)\.html\Z")


def _now_iso() -> str:
    """Return the current UTC time as an ISO-8601 microsecond-precision string.

    Microsecond precision so artifacts created in rapid succession sort
    deterministically by ``updated_at``.
    """
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


#: Shape of a wire ``content_token`` / ``expected_token``: 256 random bits as hex.
_TOKEN_RE = re.compile(r"[0-9a-f]{64}")


def _new_content_token() -> str:
    """Return a fresh random optimistic-concurrency token."""
    return os.urandom(32).hex()


def _validate_content(content: str) -> str:
    if not isinstance(content, str):
        raise ArtifactValidationError(f"content must be str, got {type(content).__name__}")
    try:
        encoded = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        # An unpaired surrogate cannot be encoded, so it can never be stored.
        # Raise ``ArtifactValidationError`` (a 400) rather than let
        # ``UnicodeEncodeError`` escape as a 500. Answered here because
        # ``create``, ``update`` and ``settle_blank`` all open with this call.
        raise ArtifactValidationError(
            "content holds an unpaired surrogate code point "
            f"({content[exc.start:exc.start + 1]!r} at index {exc.start}) that UTF-8 "
            "cannot encode, so it cannot be stored; write a paired character or drop it"
        ) from None
    if len(encoded) > MAX_CONTENT_BYTES:
        raise ArtifactValidationError(f"content exceeds {MAX_CONTENT_BYTES} bytes ({len(encoded)})")
    return content


def _fence_refuses(resolved: Path) -> bool:
    """Ask the sensitive-path fence about a path the store already canonicalised.

    *resolved* MUST be the output of ``os.path.realpath`` computed by the caller
    on the line above, in the same function: that is the precondition of
    ``security.is_sensitive_canonical_path`` (see its docstring), and the
    store's file helpers are pinned to it by ``test_artifacts_pathres.py``.

    Which gate answers is the shared entry point's decision, by thread: off the
    event loop -- a ``run_in_executor`` / ``to_thread`` worker, or a plain
    synchronous caller -- the pre-resolved gate answers with no ``mc-pathres``
    submission. ``list()`` reaches this once per ``meta.json``, and the bounded
    gate costs two pool hops per call, so a listing over a few hundred
    artifacts would fill the two-worker pool with resolutions of paths this
    store has already canonicalised; the fail-closed stall then reads as a
    sensitive-path refusal and drops healthy artifacts from the listing. On the
    loop the bounded gate stays in place, so an on-loop store call behaves as
    it always has, and a caller earns the off-pool gate by offloading, never by
    declaring anything.
    """
    return is_sensitive_canonical_path(str(resolved))


def _fence_refusal(resolved: Path, verb: str) -> str | None:
    """:func:`_fence_refuses` with wording: a resolver stall is passed through as a stall."""
    reason = canonical_path_refusal(str(resolved))
    if reason and not is_unverifiable_path_refusal(reason):
        return f"refusing to {verb} sensitive path: {resolved}"
    return reason


def _open_pinned_for_read(resolved: Path) -> int:
    """Open a store file for reading, pinned to the descriptor it returns.

    *resolved* is a path the caller has already canonicalised and judged with
    :func:`_fence_refuses`. :func:`pinned_fs.open_fenced_for_read` refuses a
    link at the final component, requires a regular file with a single link,
    and asks :func:`_fence_refuses` about the kernel's own path for the opened
    inode exactly when that path differs from the judged one. Refusals raise
    :class:`ArtifactError`; a missing file raises ``FileNotFoundError``.
    """
    return pinned_fs.open_fenced_for_read(
        resolved,
        fence=lambda fd_real: _fence_refuses(Path(fd_real)),
        refusal=ArtifactError,
    )


def _owner_only_tmp_opener(path: str, flags: int, *, dir_fd: int | None = None) -> int:
    """:func:`_owner_only_opener` for a write's staging ``.tmp``, narrowed to ``0600``.

    The staging name is fresh and created ``O_EXCL`` (:func:`_write_tmp_then_publish`),
    so the mode applies at creation; the narrowing below still holds the
    ``0600`` promise should an opener ever be handed an existing file. The
    descriptor belongs to this write alone (no lock is ever taken on a ``.tmp``),
    so it is narrowed before any byte is written. *dir_fd* anchors the open to
    the writer's pinned parent.
    """
    if dir_fd is None:
        fd = _owner_only_opener(path, flags)
    else:
        fd = os.open(path, flags, 0o600, dir_fd=dir_fd)
    if not platform_compat.IS_POSIX:
        return fd
    try:
        mode = os.fstat(fd).st_mode & 0o7777
        if mode & _GROUP_OTHER_BITS:
            os.fchmod(fd, mode & ~_GROUP_OTHER_BITS)
    except BaseException:
        os.close(fd)
        raise
    return fd


# The errnos that mean "this descriptor or filesystem has no fsync", as opposed
# to "the writeback failed"; only these may be ignored. Built with ``getattr``
# because the errno module only defines the names the host's C library has.
#
# ``errno`` is imported as ``_errno`` because the facade's ``__all__`` is derived
# from what it binds, and a bare ``import errno`` would publish the module.
_SYNC_UNSUPPORTED_ERRNOS = frozenset(
    code
    for code in (
        getattr(_errno, name, None) for name in ("EINVAL", "ENOSYS", "ENOTSUP", "EOPNOTSUPP")
    )
    if code is not None
)


def _sync_before_publish(fh: Any) -> None:
    """Flush *fh* to the device before its temp file is renamed into place.

    A rename makes the swap atomic but not durable: without ``fsync`` a crash can
    leave the name pointing at bytes still only in the page cache.

    A writeback error propagates, because delayed-allocation filesystems report a
    full disk at ``fsync``, not ``write``; the caller then skips its rename and the
    previous version stays published. An errno in :data:`_SYNC_UNSUPPORTED_ERRNOS`
    means the platform has no sync for this descriptor, and is logged and ignored.
    """
    fh.flush()
    try:
        os.fsync(fh.fileno())
    except OSError as exc:
        if exc.errno not in _SYNC_UNSUPPORTED_ERRNOS:
            raise
        logger.debug("fsync is unsupported for fd %s: %s", fh.fileno(), exc)


def _write_tmp_then_publish(
    resolved: Path,
    write_body: Callable[[Any], None],
    mode: str,
    **open_kwargs: Any,
) -> None:
    """Write a fresh staging file, sync it to the device, then rename it onto *resolved*.

    The temp file is the write's alone; nothing publishes it until the rename, so
    a failure before the rename must not leave it behind. A writeback error
    reported at ``fsync`` (:func:`_sync_before_publish`) is exactly such a
    failure: on a full disk the sync raises, the rename is skipped, and the
    half-written temp file would otherwise sit on a disk that is already
    out of room. Unlink it on any error before the rename, best-effort -- the
    original error is what the caller must see, so a failure to clean up is
    swallowed.

    Where the platform can pin (:func:`pinned_fs.supports_pinned_walk`), the
    parent the caller judged is pinned ONCE, and the temp file's creation and the
    rename both run relative to that descriptor. Addressing them by name re-walked
    every ancestor twice after the fence and the root check had answered, so an
    agent that swapped a directory inside its artifact for a link to the scratch
    root between the two published the write over the tree index. The kernel's
    own path for the pinned parent is asked of :func:`_fence_refuses` whenever it
    differs from the judged one, as the read side does.

    The staging name is unpredictable (``atomic_write_at``'s ``.<name>.<random>.tmp``
    shape) and created ``O_CREAT|O_EXCL`` on every platform. A fixed
    ``<name>.tmp`` in an agent-writable directory let a link planted there be
    followed and truncated -- onto the tree index -- and ``O_NOFOLLOW`` only
    refused that where the platform has it, which Windows does not. An exclusive
    create never opens an existing entry, link or reparse point included, so it
    holds on every platform; a planted name fails the write instead.

    The by-name rename goes through :func:`atomic_write.replace_with_retry`, so a
    scanner, indexer or reader briefly holding the destination on Windows is waited
    out rather than losing the save; a refusal that outlasts the retry is an
    :class:`ArtifactFileHeldError`, both an ``ArtifactError`` and a ``PermissionError``.
    """
    opener = open_kwargs.pop("opener", None)
    exclusive = os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    tmp_name = f".{resolved.name}.{os.urandom(8).hex()}.tmp"
    legacy_tmp = f"{resolved.name}.tmp"
    if not pinned_fs.supports_pinned_walk():
        try:
            parent_pin = platform_compat.pinned_directory(resolved.parent)
        except OSError as exc:
            if exc.errno not in (_errno.ELOOP, _errno.ENOTDIR):
                raise
            raise ArtifactError(
                f"refusing to write the artifact store file: the directory {resolved.parent!s} "
                "is a link or not a directory"
            ) from exc
        with parent_pin:
            pinned_parent = resolved.parent.resolve(strict=True)
            if os.path.normcase(str(pinned_parent)) != os.path.normcase(str(resolved.parent)):
                if _fence_refuses(pinned_parent / resolved.name):
                    raise ArtifactError(f"refusing to write sensitive path: {pinned_parent}")
            tmp = resolved.parent / tmp_name
            by_name = opener or (lambda path, flags: os.open(path, flags, 0o666))
            try:
                with open(
                    tmp, mode, opener=lambda p, f: by_name(p, f | exclusive), **open_kwargs
                ) as fh:
                    write_body(fh)
                    _sync_before_publish(fh)
                try:
                    atomic_write.replace_with_retry(tmp, resolved)
                except PermissionError as exc:
                    raise ArtifactFileHeldError(
                        f"could not save {resolved.name}: the file is in use by another "
                        "program or access was denied; close it and save again"
                    ) from exc
                legacy = resolved.parent / legacy_tmp
                _drop_legacy_tmp(legacy.lstat, legacy.unlink)
            except FileExistsError:
                raise  # the name is not ours: never unlink what this write did not create
            except BaseException:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
        return

    dir_fd = pinned_fs.pin_parent(
        str(resolved.parent), what="artifact store file", refusal=ArtifactError
    )
    try:
        pinned_real = pinned_fs.fd_real_path(dir_fd)
        if pinned_real is None:
            raise ArtifactError(f"refusing to write an unverifiable directory: {resolved.parent}")
        if os.path.normcase(pinned_real) != os.path.normcase(str(resolved.parent)):
            if _fence_refuses(Path(pinned_real) / resolved.name):
                raise ArtifactError(f"refusing to write sensitive path: {pinned_real}")

        def at_parent(path: str, flags: int) -> int:
            if opener is None:
                return os.open(path, flags | exclusive, 0o666, dir_fd=dir_fd)
            return opener(path, flags | exclusive, dir_fd=dir_fd)

        try:
            with open(tmp_name, mode, opener=at_parent, **open_kwargs) as fh:
                write_body(fh)
                _sync_before_publish(fh)
            os.replace(tmp_name, resolved.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileExistsError:
            raise  # the name is not ours: never unlink what this write did not create
        except BaseException:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        _drop_legacy_tmp(
            lambda: os.stat(legacy_tmp, dir_fd=dir_fd, follow_symlinks=False),
            lambda: os.unlink(legacy_tmp, dir_fd=dir_fd),
        )
    finally:
        os.close(dir_fd)


def _drop_legacy_tmp(lstat: Callable[[], os.stat_result], unlink: Callable[[], None]) -> None:
    """Remove a regular ``<name>.tmp`` an earlier version staged through.

    A crash there could leave earlier content at the umask's mode, and the
    random staging name above never opens it again. Only a regular file is
    that leftover; a link planted at the name is not this store's and is left
    alone. Neither call follows a link, so a swap between them is harmless.
    The leftover is normally absent, so a missing name is not logged.
    """
    try:
        if stat.S_ISREG(lstat().st_mode):
            unlink()
    except FileNotFoundError:
        return
    except OSError:
        logger.debug("artifacts: could not remove a legacy staging file", exc_info=True)


def _prepare_store_write(resolved: Path, *, owner_only: bool) -> Callable[..., int] | None:
    """Create *resolved*'s parent and return the opener for its tmp file.

    The opener takes ``(path, flags, *, dir_fd=None)``: the pinned publish in
    :func:`_write_tmp_then_publish` anchors it to the parent it pinned.
    """
    if owner_only:
        _mkdirs_owner_only(resolved.parent)
        return _owner_only_tmp_opener
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return None


def _ensure_content_token_locked(self: ArtifactStore, art: Artifact) -> None:
    """Assign and persist a token for an untokened store-backed artifact.

    Called under the store lock by paths that serve or compare the token.
    """
    if not art.content_token:
        art.content_token = _new_content_token()
        self._write_meta(art)


def _rotate_content_token_locked(self: ArtifactStore, slug: str) -> str:
    """Persist a fresh token for *slug* before its content is rewritten.

    The token lives in meta.json and the content in current.html, and the
    two writes are not atomic together. Rotating first means a failure
    between them leaves a token that refuses every earlier read (a false
    409), never one that still admits a stale save over the new content.
    Only the token is written here; the caller persists its other changes
    with the rest of its write. Called under the store lock.
    """
    token = _new_content_token()
    on_disk = self._load_meta(slug)
    on_disk.content_token = token
    self._write_meta(on_disk)
    return token


def list_versions(self: ArtifactStore, slug: str) -> _List[int]:
    """Return the sorted list of stored version numbers for a slug.

    Pruned-out older versions are absent.
    """
    slug = _validate_slug(slug)
    with self._lock:
        adir = self._artifact_dir(slug)
        if not adir.exists():
            raise ArtifactNotFoundError(f"artifact not found: {slug}")
        versions_dir = adir / "versions"
        stored: _List[int] = []
        if versions_dir.exists():
            for f in versions_dir.iterdir():
                m = _VERSION_FILE_RE.match(f.name)
                if m:
                    stored.append(int(m.group(1)))
        return sorted(set(stored))


def _artifact_dir(self: ArtifactStore, slug: str) -> Path:
    return _artifact_dir_in(self._root, slug)


def _artifact_dir_in(root: Path, slug: str) -> Path:
    """The directory of *slug* under store *root*: the one rule every store read and
    write locates an artifact by (``_artifact_dir`` for a store, and
    ``artifacts.read_stored_record`` for a read that builds none)."""
    adir = (root / slug).resolve(strict=False)
    # Defense in depth: ensure resolved path is still under root.
    if root.resolve(strict=False) not in adir.parents and adir != root.resolve(strict=False):
        raise ArtifactValidationError(f"slug escapes artifact root: {slug}")
    return adir


def _unique_slug(self: ArtifactStore, base: str) -> str:
    """Append ``-2``, ``-3`` ... until an unused slug is found."""
    candidate = base
    n = 1
    while self._artifact_dir(candidate).exists():
        n += 1
        candidate = f"{base[:75]}-{n}"
    return candidate


def _claim_slug(self: ArtifactStore, slug: str | None, name: str) -> tuple[str, str]:
    """Resolve the slug a new artifact takes, as ``(slug, collided_with)``.

    With no ``slug`` one is derived from ``name`` and suffixed until free;
    ``collided_with`` then names the derived slug when a suffix was needed, and
    is empty otherwise -- the uniquifier is the only place that knows it
    suffixed. An explicit ``slug`` is validated and refused, never renamed,
    when taken. An explicit Windows device name (``nul``, ``con``, ...) is
    refused on every platform, because Windows reports it as present in every
    folder; only a NEW claim is gated, so an existing artifact stays readable.
    The caller must hold ``self._lock`` until the directory exists.
    """
    if slug is None:
        derived = slugify(name)
        slug = self._unique_slug(derived)
        return slug, derived if slug != derived else ""
    slug = _validate_slug(slug)
    if slug in WINDOWS_DEVICE_STEMS:
        raise ArtifactValidationError(f"invalid slug {slug!r}: reserved Windows device name")
    if self._artifact_dir(slug).exists():
        raise ArtifactAlreadyExistsError(f"artifact already exists: {slug}")
    return slug, ""


def _write_artifact(self: ArtifactStore, art: Artifact, content: str) -> None:
    adir = self._artifact_dir(art.slug)
    self._mkdirs(adir / "versions")  # creates adir too
    self._write_text(adir / "current.html", content)
    self._snapshot_version(art.slug, art.version, adir / "current.html")
    art.content_token = _new_content_token()
    self._write_meta(art)


def _write_image_artifact(self: ArtifactStore, art: Artifact, data: bytes) -> None:
    """Write an image artifact: empty text body + the raster asset sidecar.

    Mirrors :meth:`_write_artifact` so image records share the same directory
    shape and every text-store helper works on them unchanged. The bytes go to
    ``asset.<ext>`` through the gated byte writer.
    """
    adir = self._artifact_dir(art.slug)
    self._mkdirs(adir / "versions")  # creates adir too
    self._write_text(adir / "current.html", art.content or "")
    self._snapshot_version(art.slug, art.version, adir / "current.html")
    assert art.image is not None  # set by create_image before this is called
    self._write_bytes(adir / f"asset.{art.image.ext}", data)
    art.content_token = _new_content_token()
    self._write_meta(art)


def _snapshot_version(self: ArtifactStore, slug: str, version: int, src: Path) -> None:
    target = self._artifact_dir(slug) / "versions" / f"v{version}.html"
    # Defense in depth: route the read through the gated helper so the
    # sensitive-path check fires on every filesystem read, even when
    # ``src`` is a store-internal path constructed by the store itself.
    # Per security rule 1: a read either goes through hooks.py or, as
    # here, asks ``is_sensitive_canonical_path`` on the canonicalised
    # path and opens through ``pinned_fs.open_fenced_for_read``.
    # A byte copy: a text read folds each ``\r\n``, and a version must hold
    # exactly what ``current.html`` holds.
    self._write_bytes(target, self._read_bytes(src))


def _write_meta(self: ArtifactStore, art: Artifact) -> None:
    path = self._artifact_dir(art.slug) / "meta.json"
    self._write_text(path, _records.encode_meta(art))


def _append_event(
    self: ArtifactStore,
    art: Artifact,
    *,
    type: str,
    by: str | None = None,
    session_id: str | None = None,
    version: int | None = None,
    from_version: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Append a lifecycle entry to ``art.events``, stamped by this module's clock.

    The entry shape and the type allowlist are
    :func:`kiro_crew.artifact_store.records.append_event`'s; the timestamp and
    the FIFO cap (``MAX_EVENTS_PER_ARTIFACT``) come from this module. The caller
    persists.
    """
    _records.append_event(
        art,
        clock=_now_iso,
        cap=MAX_EVENTS_PER_ARTIFACT,
        type=type,
        by=by,
        session_id=session_id,
        version=version,
        from_version=from_version,
        metadata=metadata,
    )


def _load_meta(self: ArtifactStore, slug: str) -> Artifact:
    path = self._artifact_dir(slug) / "meta.json"
    if not path.exists():
        raise ArtifactNotFoundError(f"artifact not found: {slug}")
    return self._read_meta_file(path)


def _read_meta_file(self: ArtifactStore, path: Path) -> Artifact:
    return _records.decode_meta(json.loads(self._read_text(path)), path)


def _read_text(self: ArtifactStore, path: Path) -> str:
    """Read a store-internal text file through a pinned descriptor (:func:`_read_store_text`)."""
    return _read_store_text(path, self._root)


def _read_store_text(path: Path, root: Path) -> str:
    """Read a text file of the store at *root* through a pinned descriptor.

    The fence is asked with the ``realpath`` computed on the line above (see
    :func:`_fence_refuses` for which gate answers, and why), and a path asked
    under *root* must still be in it once resolved (:func:`_refuse_outside`).
    The opened descriptor is checked again so a replacement at the final name
    cannot redirect the read after that first decision. The root is the only
    store state it reads, so a read that builds no store
    (``artifacts.read_stored_record``, for ``current.html``) reads through it too.
    """
    resolved = Path(os.path.realpath(path))
    if reason := _fence_refusal(resolved, "read"):
        raise ArtifactError(reason)
    _refuse_outside(root, path, resolved, "read")
    fd = _open_pinned_for_read(resolved)
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_store_text_at_most(path: Path, max_bytes: int) -> str:
    """:func:`_read_store_text` of the file named *path* itself, at most *max_bytes* long.

    *path* is judged by the fence and opened as named, not resolved first, so a link at
    its final name is refused (``ArtifactError``) instead of followed; a file longer
    than *max_bytes* raises ``ValueError``. Decoded as :func:`_read_store_text` decodes
    (UTF-8, universal newlines), so a bad byte is a ``UnicodeDecodeError``.
    """
    if reason := _fence_refusal(path, "read"):
        raise ArtifactError(reason)
    fd = _open_pinned_for_read(path)
    with os.fdopen(fd, "rb") as fh:
        data = bounded_read(fh, max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"store file is over {max_bytes} bytes: {path}")
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()


def _write_text(self: ArtifactStore, path: Path, text: str) -> None:
    """Atomically write a store-internal file through the sensitive-path fence.

    Same fence and same precondition as :meth:`_read_text`. This is the
    read+write fence (``_SENSITIVE_HOME_DIRS`` plus the keystone publish
    artifacts): the write-only superset ``is_sensitive_write_path`` guards the
    agent's file-edit tool, has no pre-resolved form, and adopting it here
    would change the decision rather than the submission path.
    """
    resolved = Path(os.path.realpath(path))
    if reason := _fence_refusal(resolved, "write"):
        raise ArtifactError(reason)
    self._refuse_outside_root(path, resolved, "write")
    # Atomic write: tmp file + rename. Inside the data home the tmp is 0600
    # before the first byte is written (created so, exclusively, under a fresh
    # name), so the published file is never readable by others.
    opener = _prepare_store_write(resolved, owner_only=self._owner_only)
    # newline="" writes the text as given. Left unset, Windows writes each "\n"
    # as "\r\n", and a CRLF document lands as CR CR LF.
    _write_tmp_then_publish(
        resolved, lambda fh: fh.write(text), "w", encoding="utf-8", newline="", opener=opener
    )


def _read_bytes(self: ArtifactStore, path: Path) -> bytes:
    """Binary sibling of :meth:`_read_text` (image asset reads).

    Same sensitive-path gate and the same descriptor checks as text reads.
    """
    resolved = Path(os.path.realpath(path))
    if reason := _fence_refusal(resolved, "read"):
        raise ArtifactError(reason)
    self._refuse_outside_root(path, resolved, "read")
    fd = _open_pinned_for_read(resolved)
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def _read_image_asset_bytes(self: ArtifactStore, path: Path) -> bytes:
    """Read an image sidecar with the open descriptor as the unit of trust.

    :meth:`_read_bytes` resolves the path, checks it, then opens it by name —
    which leaves a window where the sidecar is replaced with a link to
    something sensitive between the check and the open. The asset endpoint is
    reachable with nothing but a slug, so that window is worth closing here:
    the open is ``O_NOFOLLOW`` and the inode it actually opened is validated
    (regular file, not hardlinked), so a swapped sidecar is refused rather
    than followed.

    ``within_root`` is deliberately NOT passed to the helper: its containment
    check reads the descriptor's real path via ``/proc/self/fd`` or
    ``F_GETPATH`` and fails closed when neither is available — which is every
    Windows host, so requiring it would make image assets permanently
    unreadable there. Containment is enforced here instead, with a
    ``realpath`` comparison that behaves the same on every platform. That
    check is load-bearing rather than belt-and-braces: the helper resolves
    the path before opening it, so ``O_NOFOLLOW`` alone never sees a swapped
    symlink — it sees the target.
    """
    root = Path(os.path.realpath(self._root))
    resolved = Path(os.path.realpath(path))
    if resolved != root and root not in resolved.parents:
        raise ArtifactNotFoundError(f"image asset escapes the store root: {path.name}")
    data = hooks.safe_read_file_bytes_nolink(str(resolved), max_bytes=MAX_CONTENT_BYTES)
    if data is None:
        # Refused: not a regular file, hardlinked, or unreadable.
        # Indistinguishable from "gone" to the caller by design.
        raise ArtifactNotFoundError(f"image asset is not readable: {path.name}")
    return data


def _refuse_outside_root(self: ArtifactStore, asked: Path, resolved: Path, verb: str) -> None:
    """Refuse a read or write whose RESOLVED path has left the store.

    The four file helpers resolve the path before opening it, which is what
    keeps the sensitive-path fence honest -- but resolving is also what follows
    a link. A symlink planted at a store file (``current.html``, a version, a
    ``meta.json``) resolves to the link's target, and the fence only refuses a
    target it considers sensitive: anywhere else, the write lands outside the
    store at a path the artifact's own name does not point to, and the read
    shows that file's text as the artifact's.

    The claim is scoped to what the CALLER asked for, which is what keeps
    these general-purpose helpers general: a path that never pointed into
    the store makes no containment promise and is left to the fence alone
    (``test_artifacts_pathres`` exercises them exactly that way). A path asked
    under the store's root, as resolved or as configured, must still be in it
    once resolved -- so the only thing refused here is a link that moved a store
    file out of the store. Both spellings count because a per-artifact path is
    built on the resolved root while a whole-store scan walks the configured one.

    The root's own realpath is the comparison, because a store rooted at a
    symlinked data home is an ordinary setup and must keep working. All four
    spellings drop Windows' extended-length prefix first, so the comparison
    never turns on that prefix alone: a file resolved while another thread
    replaces it comes back prefixed (``platform_compat``'s
    ``strip_extended_length_prefix``), an unlocked listing read races exactly
    that, and a store whose data folder is set in that long form asks for
    prefixed paths.
    """
    _refuse_outside(self._root, asked, resolved, verb)


def _refuse_outside(store_root: Path, asked: Path, resolved: Path, verb: str) -> None:
    """:func:`_refuse_outside_root` for the store at *store_root*, asked without a store.

    A read that builds no store (:func:`_read_store_text`, for
    ``artifacts.read_stored_record``) asks the same question of the same root.
    """
    root = Path(platform_compat.strip_extended_length_prefix(os.path.realpath(store_root)))
    configured = Path(platform_compat.strip_extended_length_prefix(os.path.abspath(store_root)))
    asked_abs = Path(platform_compat.strip_extended_length_prefix(os.path.abspath(asked)))
    if root not in asked_abs.parents and configured not in asked_abs.parents:
        return
    try:
        Path(platform_compat.strip_extended_length_prefix(str(resolved))).relative_to(root)
    except ValueError:
        raise ArtifactError(
            f"refusing to {verb} {asked}: it resolves to {resolved}, outside the "
            f"artifact store at {root}. A link at that name would send the {verb} "
            f"somewhere the path does not name"
        ) from None


def _write_bytes(self: ArtifactStore, path: Path, data: bytes) -> None:
    """Binary sibling of :meth:`_write_text` (image asset writes).

    Same sensitive-path gate and same atomic tmp-file + rename so a reader
    never observes a half-written asset.
    """
    resolved = Path(os.path.realpath(path))
    if reason := _fence_refusal(resolved, "write"):
        raise ArtifactError(reason)
    self._refuse_outside_root(path, resolved, "write")
    opener = _prepare_store_write(resolved, owner_only=self._owner_only)
    _write_tmp_then_publish(resolved, lambda fh: fh.write(data), "wb", opener=opener)


def _prune_versions(self: ArtifactStore, slug: str) -> None:
    versions_dir = self._artifact_dir(slug) / "versions"
    if not versions_dir.exists():
        return
    files: _List[tuple[int, Path]] = []
    for f in versions_dir.iterdir():
        m = _VERSION_FILE_RE.match(f.name)
        if m:
            files.append((int(m.group(1)), f))
    if len(files) <= MAX_VERSIONS:
        return
    files.sort(key=lambda t: t[0])
    for _v, f in files[: len(files) - MAX_VERSIONS]:
        try:
            f.unlink()
        except OSError as exc:
            logger.warning("prune failed for %s: %s", f, exc)


def _iter_meta_paths(self: ArtifactStore) -> Iterator[Path]:
    if not self._root.exists():
        return
    for child in self._root.iterdir():
        if child.is_dir():
            meta = child / "meta.json"
            if meta.exists():
                yield meta


def _rmtree(path: Path) -> None:
    """Remove *path* and everything under it, anchored to PINNED directories.

    Stdlib-only (no ``shutil``), and deliberately not a walker. Screening a name
    for a link and then acting on that name are two operations on two objects,
    and every walker in the stdlib re-resolves the name in between:
    ``os.walk``'s own descent-time re-check is ``os.path.islink``, which answers
    False for a Windows junction, and ``rglob`` descends one unconditionally. A
    junction planted at a child that screened clean was therefore still
    descended, and this function unlinked the link target's files -- outside the
    artifact store. Creating a junction needs no elevation, and the agent both
    triggers a delete and can retry it, so the window is ordinary.

    :class:`platform_compat.PinnedDirectory` is what closes it, and it closes
    BOTH halves: the descent refuses a link in the open itself rather than in a
    check before it, and each removal is anchored to the directory that was
    inspected -- ``dir_fd``-relative on POSIX, and by a path the Windows pin
    holds still. A parent stays pinned while its child is being emptied, so the
    whole chain is pinned for the length of the sweep.

    Failures: each entry that will not go is logged and the sweep continues, so
    the warnings name every residual rather than stopping at the first. The
    removal of *path* itself is NOT guarded -- a residual anywhere keeps it
    non-empty, so it fails, and the caller must see that: it logs a successful
    delete and fires its ``"delete"`` event unconditionally, and a Windows
    sharing violation on a store file is an ordinary occurrence.
    """

    def _empty(pinned: platform_compat.PinnedDirectory) -> None:
        for name in sorted(pinned.names()):
            try:
                if pinned.is_link(name) or not pinned.is_dir(name):
                    pinned.unlink(name)
                    continue
                child = pinned.child_if_real_dir(name)
                if child is None:
                    # Replaced between the screen above and the open, and the open
                    # refusing IS the protection working. Whatever is at the name
                    # now is a link or a plain file, so remove it as one; a real
                    # directory (including a chain too deep to sweep) re-raises out
                    # of the helper and is reported as a residual below.
                    pinned.unlink(name)
                    continue
                with child:
                    _empty(child)
                pinned.rmdir(name)
            except OSError as exc:
                logger.warning(
                    "rmtree partial failure at %s: %s", os.path.join(pinned.path, name), exc
                )

    # The PARENT is pinned too, so even the root's own removal is anchored
    # rather than a by-name ``rmdir`` the pinning above would leave as the one
    # unprotected step.
    with platform_compat.pinned_directory(path.parent) as parent:
        with parent.child(path.name) as root:
            _empty(root)
        parent.rmdir(path.name)
