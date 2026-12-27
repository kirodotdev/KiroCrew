"""Where a session's files live, and how long its archive segments are kept.

Transcript stems and their Slack aliases, the sessions and archive directories, the
durable archive write and its retention sweep, and the file stamps the caches and
housekeeping writes use.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import logging
import os
import re
import secrets
import threading
import time as _time
from datetime import datetime
from pathlib import Path

from kiro_crew.atomic_write import fsync_dir, rename_with_retry
from kiro_crew.config.loader import KiroCrewConfig, config_dir
from kiro_crew.jsonl_util import RECORD_CAP
from kiro_crew.messaging.link import canonical_key, is_legacy_slack_key, legacy_key
from kiro_crew.owner_only_files import (
    _is_link_unsupported,
    mkdirs_owner_only,
    owner_only_opener,
)
from kiro_crew.platform_compat import IS_WINDOWS, remove_with_retry

#: Moved code logs under the facade's own logger name.
logger = logging.getLogger("kiro_crew.history")


SESSIONS_DIR_NAME = "sessions"
ARCHIVE_DIR_NAME = "archive"
ARCHIVE_RETENTION_DAYS = 7

# Separates a transcript's stem from an archive segment's timestamp. NOT a dot,
# because session keys legitimately contain dots (a Slack thread_ts), which would
# make a right-most-dot parse attribute a segment to the wrong session.
ARCHIVE_SEGMENT_DELIMITER = "__"


def _safe_mtime(path: Path) -> float | None:
    """Return a file's mtime, or None if it can't be stat'd."""
    try:
        return path.stat().st_mtime
    except OSError:
        return None


#: ``(st_mtime_ns, st_ctime_ns, st_size, st_ino)`` -- see :func:`_cache_identity`.
CacheIdentity = tuple[int, int, int, int]


def _cache_identity(stat: os.stat_result) -> CacheIdentity:
    """Return a cache stamp that survives an mtime-preserving rewrite.

    ``st_size`` rides along because the timestamps alone cannot tell two in-place
    rewrites apart when they land on one clock tick: NTFS stamps writes from a
    system clock that moves in ~1-16 ms steps, and Windows ``st_ctime`` is the
    creation time, which a rewrite never moves. An external writer that appends
    rows to an already-cached transcript within that tick would otherwise be
    served the stale parse, and a window reconcile reading it would see nothing
    to append. Size cannot catch a same-length rewrite; the invalidation
    generation covers those from this process, the flock witness those from
    another.
    """
    return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)


def _restore_mtime(path: Path, prev_mtime: float | None) -> None:
    """Restore a session file's mtime after a *housekeeping* rewrite.

    ``list_sessions`` orders sessions by file mtime as a proxy for "last
    activity", and only a genuine message :meth:`ConversationLog.append`
    should advance that. Consolidation, rotation, and metadata updates
    (tab_id backfill on restore, title/agent/folder edits, last_consolidated
    bookkeeping) are background housekeeping — they rewrite the file but do
    NOT represent new conversation activity. Left unchecked they bump the
    mtime to "now", so every gateway restart (which consolidates + rehydrates
    open slots) floats long-closed sessions to the top of the session list and
    the "most recent session" a new dashboard/Slack session resolves to becomes
    a stale, unrelated thread. Restoring the pre-write mtime keeps ordering
    faithful to real activity. No-op when ``prev_mtime`` is None (fresh file).
    """
    if prev_mtime is None:
        return
    try:
        os.utime(path, (prev_mtime, prev_mtime))
    except OSError:
        pass


def _sessions_dir() -> Path:
    return config_dir() / SESSIONS_DIR_NAME


def _archive_dir(base: Path | None = None) -> Path:
    return (base or _sessions_dir()) / ARCHIVE_DIR_NAME


#: A segment's stamp, as :func:`_archive_lines` writes it.
_SEGMENT_STAMP = re.compile(r"\d{8}-\d{6}")


def _next_segment(adir: Path, stem: str, stamp: str) -> tuple[str, int]:
    """The stamp and first ``-N`` for a segment of *stem* written now, at *stamp*.

    Readers order a chat's segments by name, so the name sorts after every segment the
    chat has, also when the local clock went back. A segment its record still counts
    though the file is gone keeps its name too: a new file there would hide the gap.
    Raises ``OSError`` when *adir* cannot be listed. The caller holds the chat's lock.
    """
    from kiro_crew.history_archive_text import recorded_rows, segment_stamp_order

    names = [path.name for path in archive_segments_listed(adir, stem)]
    names += recorded_rows(adir.parent, stem, every_chat=True)
    start = len(stem + ARCHIVE_SEGMENT_DELIMITER)
    orders = [segment_stamp_order(name[start : -len(".jsonl")]) for name in names]
    last, n = max((o for o in orders if _SEGMENT_STAMP.fullmatch(o[0])), default=("", 0))
    return (last, n + 1) if last >= stamp else (stamp, 0)


def _publish_segment(staged: Path, segment: Path) -> bool:
    """Give the whole file *staged* the name *segment*; ``False`` when that is taken.

    In one step that never replaces a file, so *segment* is absent or complete at
    every moment. The caller holds the chat's lock.
    """
    try:
        if IS_WINDOWS:
            # Refuses an existing name there.
            rename_with_retry(staged, segment)
            return True
        os.link(staged, segment)
    except FileExistsError:
        return False
    except OSError as exc:
        if not _is_link_unsupported(exc):
            raise
        # A volume without hard links. The lock keeps this chat's names as they are.
        if os.path.lexists(segment):
            return False
        rename_with_retry(staged, segment)
        return True
    # The second name. The hourly sweep removes one that stays.
    with contextlib.suppress(OSError):
        os.unlink(staged)
    return True


def _archive_lines(
    key: str, lines: list[str], reason: str, base: Path | None = None, *, retain: bool = False
) -> Path | None:
    """Append dropped message lines to archive/{key}.{YYYYMMDD-HHMMSS}.jsonl. Returns path or None.

    Durable on return: the file, the directory entry naming it and the parent
    entry naming the directory are synced before this returns, and a sync
    failure raises. Every caller archives lines its next transcript rewrite
    removes, so until the archive is on disk the transcript holds their only
    copy, and an unsynced archive could be lost to a crash that the rewrite
    survives. The parent is synced on every call, not only when this call made
    the directory: a directory that exists was not necessarily synced into its
    parent (an earlier call may have created it and then failed that sync).
    A write or sync that fails removes the file this call created before it
    raises, so a lasting fault does not leave a copy behind on every retry.
    A crash leaves no cut segment, which no read of the chat would get past: the
    text is synced under a staged name, which no reader lists and the hourly sweep
    removes, and then takes the segment's name in one step
    (:func:`_publish_segment`).
    With *retain*, the header carries ``"retain": true`` and the retention sweep
    leaves the file (:func:`_cleanup_old_archives`).
    """
    if not lines:
        return None
    import itertools

    adir = _archive_dir(base)
    mkdirs_owner_only(adir)
    now = datetime.now()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    safekey = _safe_key(key)
    stamp, first = _next_segment(adir, safekey, stamp)
    fields: dict[str, object] = {
        "_type": "archive",
        "reason": reason,
        "archived_at": now.isoformat(),
        "count": sum(1 for line in lines if line.strip()),
    }
    if retain:
        fields["retain"] = True
    header = json.dumps(fields) + "\n"
    payload = header + "".join(lines)
    staged = adir / f"{STAGED_ARCHIVE_PREFIX}{os.getpid()}-{secrets.token_hex(8)}"
    made = [staged]
    try:
        with open(staged, "x", encoding="utf-8", opener=owner_only_opener) as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        for n in itertools.count(first):
            if n - first > 1000:
                raise RuntimeError(f"Failed to create archive file after {n - first} attempts")
            suffix = f"-{n}" if n else ""
            candidate = adir / f"{safekey}{ARCHIVE_SEGMENT_DELIMITER}{stamp}{suffix}.jsonl"
            if _publish_segment(staged, candidate):
                break
        made.append(candidate)
        fsync_dir(adir)
        fsync_dir(adir.parent)
    except BaseException:
        # A failed archive is reported to the caller, which keeps the rows in the
        # transcript and retries, so this file is not their only copy. Removing it
        # keeps a fault that lasts many retries from leaving one copy per retry.
        for path in made:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Could not remove the unsynced archive %s", path, exc_info=True)
        raise
    logger.info(
        "Archived %d lines from session %s to %s (reason=%s)",
        len(lines),
        key,
        candidate.name,
        reason,
    )
    _start_cleanup(base)
    return candidate


_last_cleanup: float = 0.0

#: Name of the thread :func:`_start_cleanup` runs the retention sweep on.
ARCHIVE_RETENTION_THREAD = "kirocrew-archive-retention"
_cleanup_thread: threading.Thread | None = None
_cleanup_thread_guard = threading.Lock()


def _start_cleanup(base: Path | None) -> None:
    """Run :func:`_cleanup_old_archives` on its own thread when it is due.

    ``_archive_lines`` runs under the archived chat's transcript lock, and the
    sweep takes each expired chat's lock in turn (see
    ``history_archive_text.remove_expired_segments``). Run inline, a writer
    holding chat A that waits for chat B while chat B's rotation sweeps A would
    deadlock, so the sweep starts here holding no lock. One sweep runs at a
    time; the hourly throttle keeps this off the hot path.
    """
    global _cleanup_thread
    if _time.time() - _last_cleanup < 3600:
        return
    with _cleanup_thread_guard:
        if _cleanup_thread is not None and _cleanup_thread.is_alive():
            return
        _cleanup_thread = threading.Thread(
            target=_cleanup_quietly, args=(base,), name=ARCHIVE_RETENTION_THREAD, daemon=True
        )
        _cleanup_thread.start()


def _cleanup_quietly(base: Path | None) -> None:
    try:
        _cleanup_old_archives(base=base)
    except Exception:
        logger.warning("The archive retention sweep failed", exc_info=True)


def _resolve_retention_days() -> int:
    """Read session.archive_retention_days from config.

    Returns the configured retention window in days, or ``-1`` when cleanup is
    disabled. Also ``-1`` when the setting cannot be read: the load failed, or
    ``config.json`` or ``config.local.json`` did not read or parse and the load answered
    with defaults (:func:`~kiro_crew.config.unparsed.read_as_defaults`). The
    owner's value is unknown then and may be ``-1``, so the sweep deletes no
    expired segment and no crew log, and the first sweep after the file is fixed
    catches up.
    """
    # Deferred: mcp-core loads this module and test_mcp_helper_after_first_calls_budget pins that.
    from kiro_crew.config.unparsed import read_as_defaults

    try:
        cfg = KiroCrewConfig.load()
        if read_as_defaults(cfg):
            logger.info("Archive retention sweep skipped: a config file does not read or parse")
            return -1
        return int(cfg.session.archive_retention_days)
    except Exception:
        logger.warning("Archive retention sweep skipped: config unreadable", exc_info=True)
        return -1


def _cleanup_old_archives(retention_days: int | None = None, base: Path | None = None) -> int:
    """Delete archive files older than retention_days. Rate-limited to once per hour.

    When *retention_days* is None, the value is resolved from config
    (``session.archive_retention_days``).  A negative value disables cleanup
    entirely — the user manages archive deletion manually.

    The same pass expires closed SESSION CREW LOGS, on the same setting and inside
    the same throttle (:func:`kiro_crew.crew_log.store.sweep_expired`). One switch
    governs both because a session's message bodies live in its crew log now: a
    build that expired the transcript archive while the crew log it points into grew
    forever would keep the larger half of the same history indefinitely, and a
    second setting for it would be a second thing to find and turn off.

    Inside the same throttle, and whatever ``session.archive_retention_days``
    says, it finishes the chat deletes that left staged segments behind
    (``history_archive_text.finish_staged_archives``).
    """
    global _last_cleanup

    # Explicit negative disables cleanup immediately (no config read needed).
    if retention_days is not None and retention_days < 0:
        return 0  # cleanup disabled
    # Rate-limit guard runs BEFORE resolving retention from config so a
    # throttled call (the common case on hot archive paths) returns without
    # the expensive KiroCrewConfig.load() disk read + parse.
    now = _time.time()
    if now - _last_cleanup < 3600:
        return 0
    # Past the throttle window: stamp _last_cleanup NOW, before resolving
    # retention. Otherwise a config-resolved "disabled" (negative) would return
    # without updating the window, so every subsequent archive write would
    # re-run the expensive KiroCrewConfig.load().
    _last_cleanup = now
    # Not retention but the end of a chat delete, so the setting never turns it off.
    from kiro_crew.history_archive_text import finish_staged_archives

    finish_staged_archives(_archive_dir(base), now)
    # Resolve retention from config if not given, honoring a config-resolved
    # negative as the disable signal too.
    if retention_days is None:
        retention_days = _resolve_retention_days()
    if retention_days < 0:
        return 0  # cleanup disabled
    adir = _archive_dir(base)
    cutoff = now - retention_days * 86400
    removed = 0
    # An absent archive directory is not a reason to skip the crew log half: a
    # session can hold a crew log long before anything of its transcript is
    # archived, so returning here would leave that half uncollected until the
    # first archive ever written.
    if adir.exists():
        expired: dict[str, list[Path]] = {}
        for p in adir.glob("*.jsonl"):
            try:
                if p.stat().st_mtime < cutoff and not _retained(p):
                    stem = p.name.rpartition(ARCHIVE_SEGMENT_DELIMITER)[0]
                    expired.setdefault(stem, []).append(p)
            except OSError:
                pass
        if expired:
            removed = _remove_expired_segments(adir.parent, expired, cutoff)
    if removed:
        logger.info("Cleaned %d expired archive files (>%dd)", removed, retention_days)
    _cleanup_expired_crew_logs(retention_days, now)
    return removed


def segment_stamp(path: Path, st: os.stat_result) -> tuple:
    """What tells one state of the archive segment *path* from another without a read.

    With the change time and the inode, a segment replaced by one of the same size and
    modification time still differs.
    shortcut: on Windows ``st_ctime_ns`` is the creation time, so such a write in place is
    not seen; hash the bytes where that matters (``chat_search_cache._segment_digest``).
    """
    return (path.name, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)


def damaged_segment_header(header: object) -> bool:
    """Whether *header*, a segment's parsed first line, is not one a writer put there.

    Every writer names its ``reason``. A first line that is a message or another record,
    or names none, stands where the header was: what the rows after it are is not known.
    """
    if not isinstance(header, dict) or "role" in header:
        return True
    if header.get("_type", "archive") != "archive":
        return True
    reason = header.get("reason")
    return not isinstance(reason, str) or not reason


def is_rotate_header(header: object) -> bool:
    """Whether *header*, a segment's parsed first line, says its rows are the chat's own."""
    return (
        isinstance(header, dict)
        and header.get("reason") == "rotate"
        and not damaged_segment_header(header)
    )


def _retained(path: Path) -> bool:
    """Whether *path*'s archive header carries ``"retain": true`` (a slot save's rotation).

    Such a segment holds rows a dashboard chat would otherwise keep in its live
    file, so retention leaves it to the chat's delete. Raises ``OSError`` for a header
    that does not read as one, which may have carried it: retention keeps that segment
    too. An empty file, or an empty object with nothing after it, holds no row to keep.
    """
    with open(path, "rb") as f:
        head = f.readline(RECORD_CAP)
        rows_follow = bool(f.read(1))
    if not head:
        return False
    try:
        header = json.loads(head)
    except (ValueError, RecursionError):
        header = None
    if (header != {} or rows_follow) and damaged_segment_header(header):
        raise OSError(f"archive segment {path.name} has a damaged header")
    return header.get("retain") is True


def _remove_expired_segments(
    sessions_dir: Path, expired: dict[str, list[Path]], cutoff: float
) -> int:
    """Delete *expired* segments with their search rows; 0 when that step fails."""
    try:
        from kiro_crew.history_archive_text import remove_expired_segments

        return remove_expired_segments(sessions_dir, expired, cutoff)
    except Exception:
        logger.warning("Expired archive segments could not be removed", exc_info=True)
        return 0


def _cleanup_expired_crew_logs(retention_days: int, now: float) -> None:
    """Expire closed the sessions' logs, best-effort, never at the transcript's cost.

    Runs off the event loop: the only caller, ``_cleanup_old_archives``, runs on
    the thread ``_archive_lines`` starts (:func:`_start_cleanup`), inside the
    archive cleanup's hourly throttle.

    Imported lazily so a launch without ``KIROCREW_CREW_LOG`` skips the import.
    Failures are swallowed because this is the transcript archive path: an
    unsweepable crew log tree is a disk-space problem, and raising would fail
    the archive and lose history. The sweep logs its own counts.
    """
    try:
        from kiro_crew.crew_log.store import sweep_expired

        sweep_expired(retention_days, now=now)
    except Exception:
        logger.debug("The session's log retention sweep failed", exc_info=True)


def _safe_key(key: str) -> str:
    """Convert a session key (e.g. Slack thread_ts) to a safe filename."""
    return re.sub(r"[^\w\-.]", "_", key)


def transcript_stem(key: str) -> str:
    """The canonical filename stem *key*'s transcript and archive segments share.

    Exported so callers that account for or reclaim a session's disk usage can
    pair a session key with its files without re-deriving the sanitization. A
    second copy of that rule would drift the moment this one changed, and the
    failure is silent and destructive: the pairing misses, and a caller deleting
    "the session" removes one half and leaves the other behind.

    Prefer :func:`transcript_stems` when the answer feeds a decision about which
    files belong to a session — a Slack thread predating the canonical
    ``slack:<ts>`` key still logs under its bare thread_ts stem, and this function
    alone would not find it.
    """
    return _safe_key(key)


_TAB_ID_INDEX_STEM_PREFIX = "dashboard_chat-"
_TAB_ID_INDEX_GLOB = f"{_TAB_ID_INDEX_STEM_PREFIX}*.jsonl"


def _index_key_for_stem(stem: str) -> str:
    """The key form :attr:`ConversationLog._tab_id_index` stores for *stem*.

    One derivation shared by the index builder (which starts from a filename)
    and the in-place updater (which starts from a session key), because a second
    copy would drift the moment either side changed and the failure is silent:
    the two spellings stop matching, so an updater's lookup misses an entry that
    is really there.
    """
    return stem.replace("_", ":", 1)


def can_hold_tab_id_index_entry(key: str) -> bool:
    """True when *key*'s transcript is one :meth:`_rebuild_tab_id_index` scans.

    The index is built by globbing :data:`_TAB_ID_INDEX_GLOB`, so a transcript
    whose stem does not match can never appear in it -- a channel-keyed session
    (``slack:<ts>`` and friends) writes ``slack_<ts>.jsonl``, which the glob
    never returns. Saving such a transcript therefore cannot add, remove or
    change any index entry, which is what makes a no-op the correct response to
    one rather than an invalidation.
    """
    return transcript_stem(key).startswith(_TAB_ID_INDEX_STEM_PREFIX)


def transcript_stems(key: str) -> tuple[str, ...]:
    """Every filename stem *key*'s transcript could occupy, canonical first.

    :meth:`ConversationLog._path` falls back to the pre-migration bare
    ``thread_ts`` filename for Slack threads that predate the canonical session
    key, so one session key can legitimately resolve to either name. A caller that
    only knew the canonical stem would treat the legacy transcript as belonging to
    no session — and therefore as reclaimable while the session is still
    resumable. Returning both keeps that decision correct without duplicating the
    fallback rule.
    """
    stems = [_safe_key(key)]
    bare = legacy_key(key)
    if bare is not None:
        legacy = _safe_key(bare)
        if legacy not in stems:
            stems.append(legacy)
    return tuple(stems)


def transcript_lock_stems(key: str) -> tuple[str, ...]:
    """Canonical and bare physical lock stems for either Slack spelling.

    Unlike :func:`transcript_stems`, which preserves the caller's exact path
    identity for ownership decisions, this helper is deliberately symmetric:
    ``slack:<ts>``, ``slack_<ts>``, and bare ``<ts>`` all lock the same two
    sidecars. Non-Slack keys have one lock stem.
    """
    bare = legacy_key(canonical_key(key))
    if bare is None and key.startswith("slack_"):
        candidate = key[len("slack_") :]
        if is_legacy_slack_key(candidate):
            bare = candidate
    if bare is None:
        return (_safe_key(key),)
    return (_safe_key(f"slack:{bare}"), _safe_key(bare))


def archive_segment_split(stem_part: str) -> tuple[str, str] | None:
    """Split an archive file name without its ``.jsonl`` into ``(owner, stamp)``.

    The owner is everything before the LAST ``ARCHIVE_SEGMENT_DELIMITER``: the
    ``YYYYMMDD-HHMMSS[-N]`` stamp after it holds no underscore, while a stem may
    (``_safe_key`` keeps them), so a prefix match on ``<stem>__`` would also take
    the segments of a chat whose stem is ``<stem>__more``. ``None`` when the
    name holds no delimiter.
    """
    owner, delimiter, stamp = stem_part.rpartition(ARCHIVE_SEGMENT_DELIMITER)
    return (owner, stamp) if delimiter else None


def archive_segment_stem(name: str) -> str | None:
    """The transcript stem archive file *name* belongs to, or ``None`` if it is not a segment.

    Case-exact on the ``.jsonl`` suffix; callers compare the result to their
    stem exactly.
    """
    if not name.endswith(".jsonl"):
        return None
    split = archive_segment_split(name[: -len(".jsonl")])
    return split[0] if split else None


#: Name prefix of the folder :func:`stage_archive_removal` moves a chat's segments into.
STAGED_ARCHIVE_PREFIX = ".deleting-"

#: The file in a staged folder that names the transcript its delete was for: a JSON
#: object with that transcript's file name (``transcript``) and its metadata line's
#: ``created_at`` (``None`` when it has none).
STAGED_ARCHIVE_OWNER = ".transcript"


def stage_archive_removal(
    adir: Path, stem: str, transcript: Path, created_at: str | None
) -> list[tuple[Path, Path]]:
    """Move every archive segment of *stem* aside, for the delete of *transcript*.

    The segments move, under their own names, into one new folder
    ``.deleting-<pid>-<hex>`` in *adir*, which also records *transcript*'s name
    and *created_at* (:data:`STAGED_ARCHIVE_OWNER`). The segment glob and the
    retention sweep do not look inside it, so no reader serves them as history
    from here on, and a process exit before the delete ends leaves what
    ``history_archive_text.finish_staged_archives`` needs to finish it.
    Returns the ``(original, staged)`` pairs. A rename that fails
    moves the earlier ones back and raises, so a refused stage leaves the
    archive as it was. So does an archive directory that cannot be listed:
    :func:`archive_segments_listed` raises where a glob would report no segments.
    """
    moved: list[tuple[Path, Path]] = []
    try:
        segments = archive_segments_listed(adir, stem)
        if not segments:
            return moved
        aside = adir / f"{STAGED_ARCHIVE_PREFIX}{os.getpid()}-{secrets.token_hex(8)}"
        mkdirs_owner_only(aside)
        owner = aside / STAGED_ARCHIVE_OWNER
        with open(owner, "x", encoding="utf-8", opener=owner_only_opener) as f:
            f.write(json.dumps({"transcript": transcript.name, "created_at": created_at}))
        for segment in segments:
            staged = aside / segment.name
            try:
                rename_with_retry(segment, staged)
            except FileNotFoundError:
                # The retention sweep removed it after the listing: already gone.
                continue
            moved.append((segment, staged))
    except OSError:
        restore_staged_archive(moved)
        raise
    return moved


def restore_staged_archive(moved: list[tuple[Path, Path]]) -> None:
    """Put segments :func:`stage_archive_removal` moved aside back, best effort."""
    kept: set[Path] = set()
    for original, staged in moved:
        try:
            rename_with_retry(staged, original)
        except OSError:
            kept.add(staged.parent)
            logger.warning("archive segment left aside at %s", staged, exc_info=True)
    # A folder still holding a segment stays whole for the sweep to finish.
    for aside in {staged.parent for _original, staged in moved} - kept:
        with contextlib.suppress(OSError):
            (aside / STAGED_ARCHIVE_OWNER).unlink()
            aside.rmdir()


#: Logged with a staged file a delete could not remove: nothing serves it any more.
STAGED_PURGE_HINT = "Nothing reads it any more; remove it once that process lets go."


def purge_staged_archive(moved: list[tuple[Path, Path]]) -> None:
    """Delete the staged segments' folders once their transcript is gone.

    Each removal rides out a Windows sharing violation the way the staging
    rename does, so a file a scanner holds for a moment is still removed. A
    folder that still cannot be removed is never served as history, and the
    next ``history_archive_text.finish_staged_archives`` pass removes what is
    left, since its transcript is gone.
    """
    for aside in dict.fromkeys(staged.parent for _original, staged in moved):
        try:
            # Each file gets its own retry budget, as each segment did when staged alone.
            for entry in list(aside.iterdir()):
                remove_with_retry(entry, retry_hint=STAGED_PURGE_HINT)
            remove_with_retry(aside, retry_hint=STAGED_PURGE_HINT)
        except OSError:
            logger.warning("staged archive segments at %s not removed", aside, exc_info=True)


def archive_segments_of(adir: Path, stem: str) -> list[Path]:
    """The segments of transcript *stem* in archive directory *adir*, as a list.

    Globs ``<stem>__*.jsonl`` and keeps what the glob matched, under the OS's
    case and suffix rule, except a name whose LAST delimiter is not right after
    *stem*, which belongs to a longer stem such as ``<stem>__more``.
    ``Path.glob`` yields nothing for a folder it cannot list, so such a folder
    yields no segments here; a caller that must tell the two apart uses
    :func:`archive_segments_listed`.
    """
    kept = []
    for p in adir.glob(f"{stem}{ARCHIVE_SEGMENT_DELIMITER}*.jsonl"):
        split = archive_segment_split(p.name[: -len(".jsonl")])
        # The glob matched "<stem>__" under the OS's case rule, so an owner of
        # stem's length is that stem in whatever case the file carries.
        if split and len(split[0]) == len(stem):
            kept.append(p)
    return kept


def archive_segments_listed(adir: Path, stem: str) -> list[Path]:
    """The segments of transcript *stem* in *adir*, for a delete or a rotated read.

    An unreadable folder raises.

    :func:`archive_segments_of` globs, and ``Path.glob`` yields nothing for a
    directory it cannot list, which a delete would read as "no segments" and
    report success over the chat's archived text. This lists with
    ``os.listdir``, so only an absent *adir* is empty and any other ``OSError``
    reaches the caller. Names are matched by the same rule the glob applies,
    ``fnmatch.translate`` of ``<stem>__*.jsonl``, case-insensitive exactly where
    ``Path.glob`` is (``os.path.normcase`` folds case), so a delete takes every
    segment a reader would serve; then the same last-delimiter owner check.
    """
    try:
        names = os.listdir(adir)
    except FileNotFoundError:
        return []
    flags = 0 if os.path.normcase("Aa") == "Aa" else re.IGNORECASE
    matcher = re.compile(fnmatch.translate(f"{stem}{ARCHIVE_SEGMENT_DELIMITER}*.jsonl"), flags)
    kept = []
    for name in names:
        if not matcher.match(name):
            continue
        split = archive_segment_split(name[: -len(".jsonl")])
        if split and len(split[0]) == len(stem):
            kept.append(adir / name)
    return kept


def path_present(path: Path) -> bool:
    """Whether *path* exists, raising when that cannot be told.

    ``Path.exists`` answers ``False`` for errors other than absence on newer
    Pythons, and a delete that branches on the answer must not read "could not
    look" as "not there". Absent (or under a non-directory) is ``False``; any
    other ``OSError`` raises.
    """
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True
