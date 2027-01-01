"""What an export reads from the live home.

The walk that reads the live home by descriptor and refuses a link at any level, the
SQLite backups taken from a checkpointed database, and the session transcripts and their
companions within the manifest's budget: the session planner and writer
(:func:`_plan_sessions`, :func:`_write_sessions`) that ``kiro_crew.portability_stream``
drives when it builds the archive. Also names the installed apps an export does not
carry (:func:`unbundled_apps`), records them in the manifest (:func:`recorded_apps`) and
names on import the ones a machine has not set up (:func:`apps_not_set_up`).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path, PurePath, PurePosixPath
from typing import TYPE_CHECKING, Any

from kiro_crew import pinned_fs, platform_compat
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.chat_attachments import ATTACHMENTS_DIR_SUFFIX
from kiro_crew.history import (
    ARCHIVE_DIR_NAME,
    SESSIONS_DIR_NAME,
    THREADS_DIR_NAME,
    THREADS_SIDECAR_SUFFIX,
    ConversationLog,
)
from kiro_crew.memory_stores import is_host_local_store_state
from kiro_crew.portability_archive import (
    _MAX_IMPORT_MEMBERS,
    _MAX_IMPORT_UNCOMPRESSED,
    _MAX_SETTINGS_DOCUMENT_BYTES,
    _SKIP_LIST_OVERHEAD,
    _SKIP_LIST_RESERVE,
    _TRANSCRIPT_SUFFIX,
    EXCLUDE_DIRS,
    EXPORT_EXCLUDE,
    SKIP_EXCLUDED_BY_NAME,
    SKIP_OVER_IMPORT_BUDGET,
    SkipLog,
    _chat_stem,
    _entry_is_link,
    _in_rebuildable_dir,
    _is_damaged_segment,
    _is_excluded,
    _is_rotation_header,
    _keep_top_level_transcript,
    _read_first_line_fd,
    _rebuildable_dir_of,
    _rotation_segment_for_stem,
    _skip_record_size,
    _transcript_header_verdict,
    logger,
)
from kiro_crew.portability_templates import MAX_TEMPLATE_WARNINGS, _clip
from kiro_crew.security import is_sensitive_path
from kiro_crew.snapshot import _DB_SIDECAR_GLOBS

if TYPE_CHECKING:
    from typing import IO


def _wal_checkpoint(db_path: Path) -> None:
    """Fold what the WAL can give up into *db_path* without waiting on anyone.

    PASSIVE never takes the writer lock or waits for a reader, so an open read
    transaction cannot stall the gateway's memory writes. The export's
    backup reads committed WAL pages itself, so it does not need a full fold.
    """
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            conn.close()
        except Exception:
            logger.debug("WAL checkpoint failed for %s", db_path)


def _sqlite_logical_size(src: Path) -> int:
    """The database's logical byte size (``page_count * page_size``), WAL included.

    This is the size :func:`_backup_sqlite` writes, which exceeds the main file's
    ``st_size`` when the WAL holds committed pages, so the export's pre-pass budgets by
    it and never plans an archive import would refuse. Falls back to ``st_size``.
    """
    # Imported here so the facade does not serve the name.
    from kiro_crew.sqlite_uri import read_only_uri

    try:
        conn = sqlite3.connect(read_only_uri(src), uri=True)
        try:
            page_count = conn.execute("PRAGMA page_count").fetchone()[0]
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            return int(page_count) * int(page_size)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return src.stat().st_size


#: Read size when a database backup is copied out of its temp file. The copy is
#: the only buffer the backup holds, so this bounds its memory whatever the size of
#: the database.
_SQLITE_COPY_CHUNK_BYTES = 1024 * 1024


def _backup_sqlite(src: Path, dst: IO[bytes]) -> int:
    """Write a consistent copy of the SQLite database *src* to *dst*; return its size.

    The backup API copies the committed pages straight into a private temp file,
    which is then streamed to *dst* in fixed-size reads. The export passes the open
    archive member as *dst*, so a database of any size costs one copy buffer of
    memory, not the database. The temp file is removed before this
    returns, whether it succeeds or fails.
    """
    from kiro_crew.sqlite_uri import read_only_uri

    src_conn = sqlite3.connect(read_only_uri(src), uri=True)
    try:
        fd, tmp_name = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            disk_conn = sqlite3.connect(tmp_name)
            try:
                src_conn.backup(disk_conn)
            finally:
                disk_conn.close()
            with open(tmp_name, "rb") as copy:
                shutil.copyfileobj(copy, dst, _SQLITE_COPY_CHUNK_BYTES)
                return copy.tell()
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp_name)
    finally:
        src_conn.close()


def _keep_for_export(rel: PurePath) -> bool:
    """The old loop's by-name filters, unchanged and in the same order.

    Purely lexical, and it has to stay that way: this runs on a child the walk
    has not verified yet, so a filesystem call here would be the very probe the
    walk exists to remove.

    The old loop also asked ``is_sensitive_path`` at this point, about the
    PATHNAME. That call is gone rather than moved, because resolving an
    unverified name is the probe. The same question is still asked -- in
    :func:`_open_verified`, of the descriptor's real path -- and that was always
    the load-bearing one: a name can be re-pointed between the check and the
    open, a descriptor cannot.
    """
    # ``PurePosixPath(*rel.parts)``, never ``PurePosixPath(str(rel))``: on Windows
    # ``str(rel)`` is backslash-separated, so ``PurePosixPath`` parses the whole
    # relative path as a SINGLE component. ``.name`` is then the entire path and
    # ``.parts`` has length one, so the ``EXPORT_EXCLUDE`` basename set and the
    # ``EXCLUDE_DIRS`` walk both stop matching -- ``workspace/notes/.env`` was
    # exported on Windows. Rebuilding from ``parts`` keeps the separator the
    # exclusion rules are written against.
    if _is_excluded(PurePosixPath(*rel.parts)) or _in_rebuildable_dir(rel.parts):
        return False
    return not (rel.parts[0] == "skills" and "auto" in rel.parts)


def _keep_store_for_export(rel: PurePath) -> bool:
    """`_keep_for_export` for the ``memory_stores/`` tree, plus that tree's own two rules.

    Host-local state -- the member signing key, execution logs, local backup directories --
    stays on this host (`memory_stores.is_host_local_store_state`, the same predicate the
    snapshot applies). SQLite sidecars stay too: a store's databases are copied through the
    backup API below, which yields a self-contained file, and a ``-wal`` archived next to
    that copy would be replayed into a database it never belonged to. Lexical only, like
    the filter it extends.
    """
    if not _keep_for_export(rel):
        return False
    posix = PurePosixPath(*rel.parts)
    if is_host_local_store_state(posix.parts):
        return False
    return not any(posix.match(glob) for glob in _DB_SIDECAR_GLOBS)


#: A walk's skip reporter: ``(reason, rel)``, *reason* a ``pinned_fs`` skip code or
#: ``SKIP_EXCLUDED_BY_NAME`` for a file the walk's *keep* filter refused.
_OnSkip = Callable[[str, PurePath], None]


def _export_exclusion_rule(rel: PurePath) -> str | None:
    """The by-name rule a filter left *rel* out under, for its ``excluded_by_name`` record.

    Asked only about a file a walk's filter refused, and only to label it: which files
    are left out stays `_keep_for_export`'s answer. The label is the secret or runtime
    name matched (`EXPORT_EXCLUDE`, ``*.pid``), else the first excluded or rebuildable
    folder on the path, else ``auto`` for an auto-skill, else the tree. None when
    `_keep_for_export` keeps it, so a tree's own rule refused it: a SQLite sidecar,
    whose database is archived whole through the backup API, or a store's host-local
    state (this host's key, logs and backup locks), neither of them data left behind.
    """
    if _keep_for_export(rel):
        return None
    name = rel.parts[-1]
    if name in EXPORT_EXCLUDE:
        return name
    if name.endswith(".pid"):
        return "*.pid"
    folders = rel.parts[:-1]
    # Every part, the file's own name included, as `_is_excluded` reads them.
    found = next((p for p in rel.parts if p in EXCLUDE_DIRS), None) or _rebuildable_dir_of(
        rel.parts
    )
    if found is not None:
        return found
    return "auto" if rel.parts[0] == "skills" and "auto" in folders else rel.parts[0]


def _walk_contained(
    root_real: str,
    rel_dir: PurePath,
    keep: Callable[[PurePath], bool],
    *,
    fenced_ok: bool = False,
    on_skip: _OnSkip | None = None,
) -> Iterator[tuple[PurePath, int]]:
    """Yield ``(rel, fd)`` for every regular file under ``root_real / rel_dir``.

    The export's own enumeration, in place of ``rglob``. ``rglob`` DESCENDS a
    Windows junction, and every by-name question then asked about what it yields
    resolves that junction before any guard has run. Measured on this module
    before the change, exporting a workspace holding one pre-planted junction:
    twelve resolving calls went out through it -- four ``os.path.realpath``,
    eight ``ntpath._getfinalpathname`` -- while the export correctly archived
    nothing from behind it. Nothing being archived was never the question. If the
    junction names a UNC share those resolutions are the outbound authentication,
    and containment refusing the bytes afterwards has already paid the cost it
    exists to prevent.

    So this descends and verifies in one motion, root first:

    1. the directory is PINNED. :func:`platform_compat.pin_directory` opens it
       with ``OPEN_REPARSE_POINT``, so a junction sitting at the name fails here
       instead of being traversed -- the refusal and the open are one operation,
       not a check followed by an open. On Windows the handle also omits
       ``FILE_SHARE_DELETE``, so while it lives neither that directory nor
       anything above it can be renamed or deleted;
    2. only then is it listed, and each child classified from the listing itself
       (:func:`_entry_is_link`) -- nothing resolves a child;
    3. a child directory is descended only by re-entering at step 1, so the path
       the kernel walks to reach component *n* runs entirely through components
       already opened and verified;
    4. a child file is opened by :func:`_open_verified`, which does not follow a
       reparse point at the final name, while its whole parent chain is still
       held.

    Each pin is held for as long as the subtree under it is being produced --
    a generator frame stays alive across ``yield``, so an outer level's handle
    outlives the inner walk -- and released in ``finally``, which also runs when
    the consumer abandons the walk. Depth, not breadth, bounds how many are open.

    *keep* is asked about relative paths only and must not touch the filesystem.
    It is applied to FILES only, exactly where the old loop applied it: matching
    a directory NAME does not prune its contents, because ``_is_excluded``
    decides that through ``parts`` and did so before.

    On POSIX ``pin_directory`` is ``O_RDONLY | O_DIRECTORY | O_NOFOLLOW``. Its
    refusal of a symlinked directory is real there and is what ``rglob`` already
    did, so the set of exported files is unchanged; the anti-rename property is
    NOT real there -- POSIX has no such lock -- and nothing here relies on it.
    Containment on POSIX rests where it always did, on ``_open_verified``
    checking the descriptor's real path.

    *on_skip*, when given, hears every entry the walk passes over below the tree root
    (a link, a directory it cannot pin or list, a file *keep* refuses or that fails to
    open, an entry that is neither file nor directory), so the export can record it. A
    tree that is not there at all is not a skip.
    """
    yield from _walk_pinned(
        root_real, PurePath(), rel_dir.parts, keep, fenced_ok=fenced_ok, on_skip=on_skip
    )


def _walk_pinned(
    root_real: str,
    rel_dir: PurePath,
    descend: tuple[str, ...],
    keep: Callable[[PurePath], bool],
    *,
    fenced_ok: bool = False,
    on_skip: _OnSkip | None = None,
    listed: bool = False,
) -> Iterator[tuple[PurePath, int]]:
    """Pin ``root_real / rel_dir``, then walk it -- or step into *descend*'s first name.

    One frame per directory, and the frame that lists a directory is the frame
    that pinned it, so nothing is ever listed by a frame that did not verify it.
    The chain therefore starts at the crew root itself: the kernel walks that name
    to reach every candidate, so leaving it unpinned would leave the whole export
    hanging off a component that could still be renamed away.

    *descend* carries the components between the root and the tree being exported
    (``workspace``, ``plan_memory``, ``skills``). They are stepped through by NAME
    with no classification, which is safe for the same reason the walk needs no
    pre-check anywhere else: :func:`platform_compat.pin_directory` refuses a
    reparse point at the name itself, so a junction planted at ``workspace``
    fails at its own open rather than being followed.

    *listed* is set for a directory this walk found in its parent's listing. A
    directory that is there and will not pin -- a link, or one this process cannot
    open -- is reported; one that is absent (an optional tree) is not.
    """
    here = os.path.join(root_real, *rel_dir.parts)
    try:
        pin = platform_compat.pin_directory(here)
    except OSError:
        # not a real directory, or a reparse point: refused, not followed
        # A listed child was there: its parent's listing named it, even when a parent
        # that cannot be searched makes `lexists` fail too. Only an unlisted tree root
        # needs `lexists`, so an absent optional tree stays silent.
        if on_skip is not None and (listed or (rel_dir.parts and os.path.lexists(here))):
            # The name's own lstat, never a lookup through it.
            link = platform_compat.is_link_or_junction(here)
            on_skip(pinned_fs.SKIP_SYMLINK if link else pinned_fs.SKIP_UNREADABLE_ENTRY, rel_dir)
        return
    try:
        if descend:
            yield from _walk_pinned(
                root_real,
                rel_dir / descend[0],
                descend[1:],
                keep,
                fenced_ok=fenced_ok,
                on_skip=on_skip,
            )
            return
        try:
            with os.scandir(here) as scan:
                entries = sorted(scan, key=lambda e: e.name)
        except OSError:
            if on_skip is not None:
                on_skip(pinned_fs.SKIP_UNREADABLE_ENTRY, rel_dir)
            return
        for entry in entries:
            rel = rel_dir / entry.name
            if _entry_is_link(entry):
                if on_skip is not None:
                    on_skip(pinned_fs.SKIP_SYMLINK, rel)
                continue
            if entry.is_dir(follow_symlinks=False):
                yield from _walk_pinned(
                    root_real, rel, (), keep, fenced_ok=fenced_ok, on_skip=on_skip, listed=True
                )
                continue
            if not entry.is_file(follow_symlinks=False):
                reason = pinned_fs.SKIP_NOT_REGULAR
            elif not keep(rel):
                reason = SKIP_EXCLUDED_BY_NAME
            else:
                fd = _open_verified(
                    os.path.join(root_real, *rel.parts), root_real, fenced_ok=fenced_ok
                )
                if fd is not None:
                    yield rel, fd
                    continue
                reason = pinned_fs.SKIP_UNREADABLE_ENTRY
            if on_skip is not None:
                on_skip(reason, rel)
    finally:
        with contextlib.suppress(OSError):
            os.close(pin)


def _open_verified(target: str, root_real: str, *, fenced_ok: bool = False) -> int | None:
    """Open *target* without following a link at its name, and vet the descriptor.

    Split out so :func:`_open_contained_file` can hold the ancestor pins across the whole
    of it: the descriptor checks below are only worth anything while the path they
    were reached through is still the path that was verified.

    *fenced_ok* admits a file the agent fence (`is_sensitive_path`) covers, and is set
    for exactly one walk: ``memory_stores/``. That whole tree is fenced so a crew's agent
    cannot read another crew's memory; the export is the OPERATOR downloading their own
    install, and a private store is their memory as much as the default one is. The
    fence is not the only screen, so lifting it lifts nothing else: containment in the
    data home, the regular-file and single-link checks and the tree's own lexical filter
    all still apply, and the filter is what keeps the one credential that lives under
    the tree (the member signing key) out of the archive.
    """
    try:
        fd = platform_compat.open_file_no_reparse(target, nonblocking=True)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if st.st_nlink > 1:
            # A hardlink is invisible to every path-based guard: it shares the
            # target's inode, so the fd's real path is the ALIAS's own name --
            # `fd_real_path` reports the path the descriptor was opened by, not a
            # canonical one -- and `is_sensitive_path` is then asked about an
            # innocent workspace name while the bytes behind it are a credential
            # file's. `O_NOFOLLOW` has no link to refuse, because there is no
            # symlink. Only the link COUNT, read off this descriptor, sees it.
            #
            # Refused rather than resolved: there is no way to ask "which of my
            # names is the sensitive one?", and the cost is honest and small --
            # a workspace file that legitimately has a second link is left out of
            # the export. Same rule and same reasoning as
            # `pinned_fs.refuse_hardlink_alias` and
            # `hooks.safe_read_file_bytes_nolink`.
            return None
        real = pinned_fs.fd_real_path(fd)
        if real is None:
            return None  # cannot witness containment -> fail closed
        # `fd_real_path` folds the `\\?\` prefix off `real`; fold the root the same way.
        root_cmp = platform_compat.strip_extended_length_prefix(root_real)
        try:
            if os.path.commonpath([real, root_cmp]) != root_cmp:
                return None
        except ValueError:  # different drives on Windows
            return None
        if not fenced_ok and is_sensitive_path(real):
            return None
        # The fence's targets keep the root's own spelling, so ask in that one too.
        if not fenced_ok and root_cmp != root_real:
            if is_sensitive_path(root_real + real[len(root_cmp) :]):
                return None
    except OSError:
        return None
    else:
        held, fd = fd, -1
        return held
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)


@contextlib.contextmanager
def _open_contained_file(root_real: str, rel: PurePath) -> Iterator[int | None]:
    """Open one export file with every ancestor pinned until its descriptor closes."""
    with contextlib.ExitStack() as held:
        here = root_real
        try:
            for part in ("", *rel.parts[:-1]):
                here = os.path.join(here, part)
                pin = platform_compat.pin_directory(here)
                held.callback(os.close, pin)
        except OSError:
            yield None
            return
        fd = _open_verified(os.path.join(root_real, *rel.parts), root_real)
        if fd is not None:
            held.callback(os.close, fd)
        yield fd


# ZIP's DOS date fields have a seven-bit year and two-second resolution.
_ZIP_DATE_MIN = (1980, 1, 1, 0, 0, 0)
_ZIP_DATE_MAX = (2107, 12, 31, 23, 59, 58)


def _zip_date_time(epoch: float) -> tuple[int, int, int, int, int, int]:
    """Clamp header time only; session manifests retain the descriptor's true epoch."""
    try:
        date_time = time.localtime(epoch)[:6]
    except (OSError, OverflowError, ValueError):
        # Some platforms cannot convert negative or very large filesystem epochs.
        return _ZIP_DATE_MIN if epoch < 0 else _ZIP_DATE_MAX
    return min(_ZIP_DATE_MAX, max(_ZIP_DATE_MIN, date_time))


def _add_from_fd(zf: zipfile.ZipFile, fd: int, arcname: str) -> None:
    """Stream the bytes behind *fd* into *zf* as *arcname*.

    ``ZipFile.write`` takes a NAME and opens it itself, which is the re-open
    :func:`_open_contained_file` exists to remove, so the entry is built by hand instead.
    Streaming rather than reading the file whole is deliberate: a workspace file
    has no size bound here, and the export copies one of any size.

    The entry's timestamp and mode come from the same descriptor, so the metadata
    describes the bytes actually archived — not whatever the name pointed at when
    the header was built.

    ``force_zip64`` is required: a streamed entry does not know its size when the
    header is written, so a file over ``zipfile.ZIP64_LIMIT`` (an ordinary multi-GiB
    dataset under ``workspace/``) would raise ``RuntimeError`` part-way through.
    """
    st = os.fstat(fd)
    info = zipfile.ZipInfo(arcname, date_time=_zip_date_time(st.st_mtime))
    info.compress_type = zf.compression
    info.external_attr = (st.st_mode & 0xFFFF) << 16
    os.lseek(fd, 0, os.SEEK_SET)
    with (
        os.fdopen(os.dup(fd), "rb", closefd=True) as src,
        zf.open(info, "w", force_zip64=True) as dest,
    ):
        shutil.copyfileobj(src, dest)


def _add_session_from_fd(
    zf: zipfile.ZipFile, fd: int, arcname: str, mtimes: dict[str, float]
) -> None:
    """Record absolute activity time from the same descriptor as the archived bytes."""
    mtime = os.fstat(fd).st_mtime
    _add_from_fd(zf, fd, arcname)
    mtimes[arcname] = mtime


#: Minimum manifest allowance in the archive's uncompressed-byte budget. The actual
#: envelope is measured too, including the three counters at their maximum width.
_MANIFEST_BASE_RESERVE = 64 * 1024
#: Per record, beyond its JSON-encoded name: a float takes at most 24 ASCII bytes;
#: indentation, colon, comma and newline take 8. This allowance covers both.
_MANIFEST_PER_MEMBER_RESERVE = 64


#: The stem order a streaming export's pre-pass hands the writer, most-recent-first.
#: The writer judges each stem authoritatively (privacy + running import budget), so
#: this only steers order; ``None`` lets the writer discover and sort the stems.
_SessionOrder = list[str]


def _write_sessions(
    zf: zipfile.ZipFile,
    mc_real: str,
    prefix: str,
    mtimes: dict[str, float],
    *,
    manifest: dict,
    order: list[str] | None = None,
    skips: SkipLog | None = None,
) -> tuple[int, int, int]:
    """Write the persistent dashboard chats into *zf*; ``(exported, withheld, skipped)``.

    Each transcript is reopened and judged under its canonical history lock, which
    stays held through its threads and images so a deleted chat's private
    replacement cannot donate companions. The judgment -- privacy header and
    whether the chat still fits the archive's import budget -- happens under that
    same lock, immediately before the bytes are written, so a chat turned private
    or grown past the cap after the pre-pass is left out of the archive, not
    exported stale. The returned counts describe what the archive actually holds.

    Chats are budgeted against the caps import enforces (`_MAX_IMPORT_MEMBERS`,
    `_MAX_IMPORT_UNCOMPRESSED`), counting every member already in *zf* plus a manifest
    reserve, so the archive passes this build's own import check. The budget is charged
    from what each chat ACTUALLY adds to *zf*, so one that grew since the pre-pass
    cannot push the archive over the ceiling.

    *order* is the stem order to attempt, most-recent-first (the pre-pass's plan);
    ``None`` discovers and sorts the candidates here.

    *skips* records each chat left out: one past the budget by its transcript's path
    (``over_import_budget``), after its header said it is not private. A transcript that
    does not open could be a private chat's, so it is only counted, under the
    ``sessions`` folder (``unreadable_entry``); a withheld private chat is counted in
    ``sessions_withheld`` alone. Neither is named.
    """
    # Imported here so the facade does not serve the name.
    from kiro_crew.chat_sandbox_floor import has_floor

    stems = order if order is not None else _session_candidates(mc_real)

    manifest_base = _session_manifest_base(manifest, stems)
    manifest_bytes_left = _MAX_SETTINGS_DOCUMENT_BYTES - manifest_base
    infos = zf.infolist()
    members_left = _MAX_IMPORT_MEMBERS - len(infos) - 1
    bytes_left = (
        _MAX_IMPORT_UNCOMPRESSED
        - sum(i.file_size for i in infos)
        - max(_MANIFEST_BASE_RESERVE, manifest_base)
    )

    history = ConversationLog(base_dir=Path(mc_real) / SESSIONS_DIR_NAME)
    exported = withheld = skipped = 0
    for stem in stems:
        with history.locked_stems([stem]):
            rel = PurePath(SESSIONS_DIR_NAME, f"{stem}{_TRANSCRIPT_SUFFIX}")
            with _open_contained_file(mc_real, rel) as transcript_fd:
                if transcript_fd is None:
                    if skips is not None:
                        skips.count(pinned_fs.SKIP_UNREADABLE_ENTRY, SESSIONS_DIR_NAME)
                    continue
                # Recheck privacy under the write lock: a chat planned while
                # persistent can be turned incognito/temporary before the stream
                # reaches it, and a restricted transcript (and its companions) must
                # never travel.
                if _transcript_header_verdict(_read_first_line_fd(transcript_fd)) is not None:
                    withheld += 1
                    continue
                if has_floor(stem):
                    # No archive carries a floor: imported, the chat would start looser.
                    logger.warning("Export: left out chat %r, its sandbox floor stays here", stem)
                    withheld += 1
                    continue
                members = 1
                manifest_need = _manifest_entry_size(f"{prefix}/{rel.as_posix()}")
                need = os.fstat(transcript_fd).st_size
                for comp_rel, fd in _chat_companions(mc_real, stem):
                    members += 1
                    need += os.fstat(fd).st_size
                    manifest_need += _manifest_entry_size(f"{prefix}/{comp_rel.as_posix()}")
                need += manifest_need
                if (
                    members > members_left
                    or need > bytes_left
                    or manifest_need > manifest_bytes_left
                ):
                    skipped += 1
                    if skips is not None:
                        skips.add(SKIP_OVER_IMPORT_BUDGET, rel.as_posix())
                    continue
                before = len(zf.infolist())
                _add_session_from_fd(zf, transcript_fd, f"{prefix}/{rel.as_posix()}", mtimes)
            for comp_rel, fd in _chat_companions(mc_real, stem):
                _add_session_from_fd(zf, fd, f"{prefix}/{comp_rel.as_posix()}", mtimes)
            # Charge what was actually written, so a chat that grew (or a companion
            # that appeared) between sizing and write still counts against the cap.
            written = zf.infolist()[before:]
            members_left -= len(written)
            written_manifest_bytes = sum(_manifest_entry_size(i.filename) for i in written)
            manifest_bytes_left -= written_manifest_bytes
            bytes_left -= sum(i.file_size for i in written) + written_manifest_bytes
            exported += 1
    return exported, withheld, skipped


def _session_candidates(mc_real: str) -> list[str]:
    """The dashboard chat stems, most recently active first (transcript mtime)."""
    candidates: list[tuple[float, str]] = []
    for rel, fd in _walk_contained(
        mc_real, PurePath(SESSIONS_DIR_NAME), _keep_top_level_transcript
    ):
        try:
            mtime = os.fstat(fd).st_mtime
        finally:
            os.close(fd)
        stem = _chat_stem(rel.parts[1])
        if stem is not None:
            candidates.append((mtime, stem))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [stem for _mtime, stem in candidates]


def _session_manifest_base(manifest: dict, stems: list[str]) -> int:
    """The manifest envelope's byte reserve, with the three counters at full width.

    It also reserves room for the ``skipped`` records the chat selection may add
    (:func:`_session_skips_reserve`).

    Each after-selection counter is at most the candidate count. Measure the real
    envelope (host/user strings included) at those upper bounds, using the writer's
    indent and default ASCII escaping.
    """
    candidate_count = len(stems)
    envelope = {
        **manifest,
        "contents": {
            **manifest["contents"],
            "session_count": candidate_count,
            "sessions_withheld": candidate_count,
            "sessions_skipped_size": candidate_count,
        },
        "session_mtimes": {},
    }
    # A nonempty nested map adds a newline plus two closing-brace indent spaces.
    return len(json.dumps(envelope, indent=2).encode("utf-8")) + 3 + _session_skips_reserve(stems)


def _session_skips_reserve(stems: list[str]) -> int:
    """Bytes the ``skipped`` records of the chats left out can add: one per stem at most."""
    total = _SKIP_LIST_OVERHEAD
    for stem in stems:
        rel = f"{SESSIONS_DIR_NAME}/{stem}{_TRANSCRIPT_SUFFIX}"
        total += _skip_record_size(SKIP_OVER_IMPORT_BUDGET, rel)
        if total >= _SKIP_LIST_RESERVE:
            return _SKIP_LIST_RESERVE
    return total


def _plan_sessions(
    mc_real: str,
    prefix: str,
    *,
    base_members: int,
    base_bytes: int,
    manifest: dict,
) -> tuple[list[str], int]:
    """Estimate the chat selection stat-only; ``(order, skipped)``.

    Runs before the first body byte of a streaming export, so the handler can send
    the ``X-Kirocrew-Sessions-Skipped-Size`` header. ``order`` is EVERY candidate
    stem, most-recent-first; :func:`_write_sessions` judges each one under its write
    lock and counts the totals the manifest records. ``skipped`` is only an estimate:
    chats can turn private, grow, shrink or be deleted before the write.

    *base_members* / *base_bytes* describe the non-session members this export will
    carry, measured stat-only (:func:`_measure_nonsession_footprint`). A SQLite
    member is sized by its logical page total (committed WAL included), the same
    bytes its backup writes, so the estimate does not undercount an active store.
    """
    from kiro_crew.chat_sandbox_floor import has_floor

    candidates = _session_candidates(mc_real)

    manifest_base = _session_manifest_base(manifest, candidates)
    manifest_bytes_left = _MAX_SETTINGS_DOCUMENT_BYTES - manifest_base
    members_left = _MAX_IMPORT_MEMBERS - base_members - 1
    bytes_left = _MAX_IMPORT_UNCOMPRESSED - base_bytes - max(_MANIFEST_BASE_RESERVE, manifest_base)

    history = ConversationLog(base_dir=Path(mc_real) / SESSIONS_DIR_NAME)
    skipped = 0
    for stem in candidates:
        with history.locked_stems([stem]):
            rel = PurePath(SESSIONS_DIR_NAME, f"{stem}{_TRANSCRIPT_SUFFIX}")
            with _open_contained_file(mc_real, rel) as transcript_fd:
                if transcript_fd is None:
                    continue
                if _transcript_header_verdict(
                    _read_first_line_fd(transcript_fd)
                ) is not None or has_floor(stem):
                    continue  # the writer counts the authoritative withheld total
                members = 1
                manifest_need = _manifest_entry_size(f"{prefix}/{rel.as_posix()}")
                need = os.fstat(transcript_fd).st_size
                for comp_rel, fd in _chat_companions(mc_real, stem):
                    members += 1
                    need += os.fstat(fd).st_size
                    manifest_need += _manifest_entry_size(f"{prefix}/{comp_rel.as_posix()}")
                need += manifest_need
                if (
                    members > members_left
                    or need > bytes_left
                    or manifest_need > manifest_bytes_left
                ):
                    skipped += 1
                    continue
            members_left -= members
            manifest_bytes_left -= manifest_need
            bytes_left -= need
    return candidates, skipped


def _manifest_entry_size(arcname: str) -> int:
    """Reserve a record using the manifest writer's default JSON string escaping."""
    return len(json.dumps(arcname).encode("utf-8")) + _MANIFEST_PER_MEMBER_RESERVE


def _chat_companions(mc_real: str, stem: str) -> Iterator[tuple[PurePath, int]]:
    """``(rel, fd)`` for each companion of *stem* that travels; each fd closes on resume.

    The reply-thread sidecar, the flat image directory and the retained rotation
    segments. Callers hold the chat's history lock across the whole iteration.
    """
    sidecar = PurePath(SESSIONS_DIR_NAME, THREADS_DIR_NAME, f"{stem}{THREADS_SIDECAR_SUFFIX}")
    with _open_contained_file(mc_real, sidecar) as sidecar_fd:
        if sidecar_fd is not None:
            yield sidecar, sidecar_fd
    # sessions/<stem>.attachments/ is flat: only its direct files travel.
    images = PurePath(SESSIONS_DIR_NAME, f"{stem}{ATTACHMENTS_DIR_SUFFIX}")
    for rel, fd in _walk_contained(
        mc_real,
        images,
        lambda rel: len(rel.parts) == 3 and rel.parts[1] == f"{stem}{ATTACHMENTS_DIR_SUFFIX}",
    ):
        try:
            yield rel, fd
        finally:
            os.close(fd)
    archive = PurePath(SESSIONS_DIR_NAME, ARCHIVE_DIR_NAME)
    for rel, fd in _walk_contained(
        mc_real,
        archive,
        lambda rel: len(rel.parts) == 3 and _rotation_segment_for_stem(rel.name, stem),
    ):
        try:
            first = _read_first_line_fd(fd)
            if _is_rotation_header(first):
                yield rel, fd
            elif _is_damaged_segment(first):
                logger.warning("Export: left behind %r, its header is damaged", rel.name)
        finally:
            os.close(fd)


def unbundled_apps() -> tuple[list[str], int]:
    """The installed apps a whole-install export leaves behind, with their data.

    No export carries an app or its data, so every installed app is named except a
    built-in that is off (:func:`_named_apps`). Returns ``(names, more)``, sorted
    case-insensitively and bounded like
    :func:`~kiro_crew.portability_templates.unbundled_agent_templates`.
    """
    names = sorted((app["name"] for app in _named_apps()), key=lambda n: (n.casefold(), n))
    kept = names[:MAX_TEMPLATE_WARNINGS]
    return [_clip(n) for n in kept], len(names) - len(kept)


#: Most apps a whole-install export records in its manifest for the import to name
#: (:func:`recorded_apps`), as many as it lists agent templates.
MAX_RECORDED_APPS = 200


def recorded_apps() -> tuple[list[dict[str, Any]], int]:
    """The apps :func:`unbundled_apps` names, as the export's manifest records them.

    Each is ``{"id", "name", "enabled"}`` in id order, its name clipped, at most
    :data:`MAX_RECORDED_APPS`, so the import can name the ones the other machine has
    not set up (:func:`apps_not_set_up`). Returns ``(rows, past_cap)``: *past_cap*
    counts the named apps past the cap, which the manifest records so the import can
    say it did not check them.
    """
    named = _named_apps()
    kept = named[:MAX_RECORDED_APPS]
    return [{**app, "name": _clip(app["name"])} for app in kept], len(named) - len(kept)


def _named_apps() -> list[dict[str, Any]]:
    """Every installed app the export names, in id order: ``{"id", "name", "enabled"}``.

    A folder with no install record is not an installed app (an uninstall that kept
    the app's data leaves one). A built-in that is off, adopted onto its repository or
    not, is not named: every install registers it switched off, and nothing on disk
    tells one the person used from one they never opened. A record that cannot be read
    is named, as on, never a failed export. ``name`` is what the Apps page shows, the
    manifest's display name or else the id, so a damaged manifest still names the app.
    Read-only: it creates no folder, and an unreadable apps folder answers ``[]``,
    because this feeds warnings and must never fail the export.
    """
    from kiro_crew.apps import manager  # noqa: PLC0415 -- the apps family imports heavily
    from kiro_crew.apps.builtin_adoption import is_adopted_record  # noqa: PLC0415 -- as above

    try:
        ids = manager._recorded_app_names(manager.apps_dir())
    except OSError as exc:
        logger.warning("Export: could not list the installed apps: %s", exc)
        return []
    named: list[dict[str, Any]] = []
    for app_id in ids:
        try:
            if not (manager.app_dir(app_id) / manager.INSTALLED_META_FILENAME).is_file():
                continue
            record = manager._read_installed(app_id)
            if (
                record is not None
                and not record.enabled
                and (manager._builtin_owns_install(record) or is_adopted_record(app_id, record))
            ):
                continue
            on = record is None or record.enabled
        except Exception:  # noqa: BLE001 - app-writable record: unreadable reads as named
            on = True
        named.append({"id": app_id, "name": manager._app_display_name(app_id), "enabled": on})
    return named


def apps_not_set_up(manifest: object) -> tuple[list[str], int, int]:
    """The apps an archive's *manifest* records (:func:`recorded_apps`) that this install
    has not set up: no install record here, or on there and off here.

    An app that was off there and is installed here is not named, so a restore onto the
    same machine does not ask to turn on an app the person turned off. A record here
    that cannot be read counts as installed and off. The manifest is the archive's, so
    an id that is not an app name is skipped and a name is clipped; an older archive,
    with no list, names none. Returns ``(names, more, unlisted)``, *names* and *more*
    bounded like :func:`unbundled_apps`. *unlisted* counts the other machine's apps
    nothing here checked: the export's ``unbundled_apps_past_cap`` and the list's rows
    past :data:`MAX_RECORDED_APPS`.
    """
    from kiro_crew.apps import manager  # noqa: PLC0415 -- as above
    from kiro_crew.apps.execution import APP_NAME_RE  # noqa: PLC0415 -- as above

    rows = manifest.get("unbundled_apps") if isinstance(manifest, dict) else None
    if not isinstance(manifest, dict) or not isinstance(rows, list):
        return [], 0, 0
    past_cap = manifest.get("unbundled_apps_past_cap")
    unlisted = max(0, len(rows) - MAX_RECORDED_APPS)
    if isinstance(past_cap, int) and not isinstance(past_cap, bool) and past_cap > 0:
        unlisted += past_cap
    names: list[str] = []
    for row in rows[:MAX_RECORDED_APPS]:
        app_id = row.get("id") if isinstance(row, dict) else None
        if not isinstance(app_id, str) or APP_NAME_RE.fullmatch(app_id) is None:
            continue
        if _set_up_here(manager, app_id, was_on=row.get("enabled") is not False):
            continue
        name = row.get("name")
        names.append(name if isinstance(name, str) and name.strip() else app_id)
    names.sort(key=lambda n: (n.casefold(), n))
    kept = names[:MAX_TEMPLATE_WARNINGS]
    return [_clip(n) for n in kept], len(names) - len(kept), unlisted


def _set_up_here(manager: Any, app_id: str, *, was_on: bool) -> bool:
    """Whether this install has *app_id*, and has it on when it *was_on* there."""
    try:
        if not (manager.app_dir(app_id) / manager.INSTALLED_META_FILENAME).is_file():
            return False
        if not was_on:
            return True
        record = manager._read_installed(app_id)
    except Exception:  # noqa: BLE001 - app-writable record: unreadable reads as off
        return False
    return record is not None and record.enabled
