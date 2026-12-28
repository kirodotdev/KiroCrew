"""The live ``source_path`` pointer of an ``ArtifactStore`` artifact.

The roots a pointer may name (``allowed_source_roots``), the descriptor-pinned read
of the pointed-to file and its write-back, and ``relocate``, which moves the pointer.

Each function here is an ``ArtifactStore`` method: the class binds it by name, so it
reads the store's own state on the instance, and a patch of the method on the class or
on an instance reaches every caller.

Instance fields read: ``_root`` and ``_lock``.
Instance fields written: none.
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import hooks
from kiro_crew.artifact_source import is_verifiable_root
from kiro_crew.artifact_store import dashboard_package as _dashboard
from kiro_crew.artifact_store.model import Artifact, ArtifactValidationError
from kiro_crew.artifact_store.rules import _validate_slug, _validate_source_path
from kiro_crew.artifacts_disk import MAX_CONTENT_BYTES
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.security import as_written_refusal, is_sensitive_path

if TYPE_CHECKING:
    from kiro_crew.artifacts import ArtifactStore

#: The store's own logger, shared with :mod:`kiro_crew.artifacts`, so a log filter or
#: capture keyed on that name sees this code's records.
logger = logging.getLogger("kiro_crew.artifacts")


def allowed_source_roots(self: ArtifactStore, source_root: str = "") -> list[Path]:
    """Resolved directory roots a file-backed ``source_path`` may live under.

    SINGLE producer of this set. Three sites consume it — the live read
    (:meth:`_try_read_source_path`), the live write
    (:meth:`_try_write_source_path`), and the relocate handler's containment
    barrier in ``dashboard/handlers/artifacts_parts/item_lifecycle.py`` — and
    they had drifted apart: the handler's copy omitted the data-home root, so
    relocate refused paths the store would happily read.

    The set is:

    * the user's home directory;
    * the data home (this store's parent — ``~/.kiro/crew`` in production,
      a tmp dir under test);
    * every operator-configured ``publish.relocate_roots`` entry;
    * when supplied, the artifact's own ``source_root`` — the project root
      that authorized the link at create time. This is what lets a linked
      project file outside ``$HOME`` (``/workplace/user/repo/doc.md``) be
      read at all, without widening the default set for every artifact.

    Callers MUST keep the ``p == r or p.is_relative_to(r)`` comparison
    INLINE at the call site. CodeQL's path-injection taint tracker only
    recognizes that sanitizer intra-procedurally, so moving the comparison
    into this method would reopen the alert
    (``handlers/artifacts_parts/item_lifecycle.py`` documents the same
    constraint). This method only assembles the roots; it never decides
    containment.
    """
    from kiro_crew.platform_compat import strip_extended_length_prefix

    allowed = [Path.home().resolve(), self._root.resolve().parent]
    try:

        for extra in KiroCrewConfig.load().publish.relocate_roots:
            if isinstance(extra, str) and extra.strip():
                allowed.append(Path(extra).expanduser().resolve())
    except Exception:
        pass
    # A persisted source_root is a HINT, not authority: meta.json lives in
    # the agent-writable data home, so honouring it verbatim would let a
    # forged record (source_root="/", source_path="/etc/passwd") widen this
    # boundary to the whole filesystem. Re-verify it against something a
    # metadata write cannot fake.
    if source_root and isinstance(source_root, str) and source_root.strip():
        if is_verifiable_root(source_root):
            try:
                allowed.append(Path(source_root).expanduser().resolve())
            except (OSError, ValueError):  # pragma: no cover — defensive
                logger.warning("unusable source_root %r; ignoring", source_root)
        else:
            logger.warning(
                "source_root %r no longer verifies as a project root; ignoring",
                source_root,
            )
    # Spelled without Windows' ``\\?\`` prefix, like the path each consumer
    # compares against them.
    return [strip_extended_length_prefix(r) for r in allowed]


def _try_read_source_path(
    self: ArtifactStore, source_path: str, source_root: str = ""
) -> str | None:
    """The text of :func:`_try_read_source_bytes`; malformed UTF-8 reads as U+FFFD."""
    raw = _try_read_source_bytes(self, source_path, source_root)
    # errors='replace' keeps the artifact viewable with malformed UTF-8,
    # including a multi-byte character the truncation cut in half.
    return None if raw is None else raw.decode("utf-8", errors="replace")


def _try_read_source_bytes(
    self: ArtifactStore, source_path: str, source_root: str = ""
) -> bytes | None:
    """Read the source file for a file-backed artifact (live pointer).

    Returns None on any failure (missing file, permission denied,
    sensitive path, outside allowed roots, oversize). Caller falls back
    to the artifact's own snapshot in that case so a missing/moved
    source doesn't break the artifact view — and MUST surface
    ``source_missing`` so that fallback isn't mistaken for a healthy,
    in-sync live pointer.

    ``source_root`` is the artifact's recorded authorizing root; pass
    ``meta.source_root`` so a linked project file outside ``$HOME``
    resolves. See :meth:`allowed_source_roots`.
    """
    try:
        # Resolve before the security check so traversal segments
        # (`..`) and symlinks pointing into sensitive locations can't
        # bypass is_sensitive_path. A benign-looking
        # `source_path` with `../../etc/shadow` would otherwise sneak
        # past, since is_sensitive_path() inspects the literal string.
        # Windows' ``\\?\`` prefix folded off (lexically) so a file resolved
        # mid-replace compares equal to its plain-spelled root.
        from kiro_crew.platform_compat import (
            names_a_verbatim_only_file,
            strip_extended_length_prefix,
        )

        resolved = Path(source_path).expanduser().resolve()
        # The folded path is the one read, so a name only the prefixed spelling
        # reaches is refused: its plain spelling names a different file.
        if names_a_verbatim_only_file(resolved):
            return None
        p = strip_extended_length_prefix(resolved)
        if not p.is_absolute():
            return None
        if is_sensitive_path(str(p)) or as_written_refusal(
            str(p), pre_resolved=True, handed=os.path.abspath(os.path.expanduser(source_path))
        ):
            return None
        # Root-confinement re-check on every read: a symlink replacement
        # after relocate could escape the allowed roots if we only checked
        # at set time. Re-validate that the RESOLVED path is under the
        # user's home, the KIROCREW_HOME tree, a configured relocate root,
        # or the artifact's own recorded source_root.
        allowed = self.allowed_source_roots(source_root)
        # Comparison stays INLINE (not in a helper) — CodeQL's taint
        # tracker needs the is_relative_to sanitizer to guard the SAME
        # `p` the reads below use.
        containing = next((r for r in allowed if p == r or p.is_relative_to(r)), None)
        within_root = containing is not None
        if not within_root:
            logger.warning(
                "source_path %r resolved outside allowed roots; refusing read", source_path
            )
            return None
        if not p.exists() or not p.is_file():
            # Dead pointer. Logged at WARNING (not silence) because the
            # caller falls back to the snapshot, which makes this
            # invisible in the artifact view unless it's reported.
            logger.warning(
                "source_path %r no longer exists (or is not a regular file); "
                "artifact falls back to its last snapshot",
                source_path,
            )
            return None
        # Bound the read at the file level: ``p.read_text()`` would load a
        # multi-GB file into memory before any size check.
        # Read through the descriptor-pinned helper rather than by name.
        # The containment check above is on a RESOLVED path, which still
        # leaves a check-to-use window: the final component, or an ancestor
        # directory, can be swapped for a symlink before the open, so the
        # bytes could come from a file outside `containing`. The helper opens
        # with O_NOFOLLOW and re-verifies the OPENED inode's real path
        # against the same root, so the inode validated is the inode read.
        raw = hooks.safe_read_file_bytes_nolink(
            str(p),
            within_root=str(containing),
            max_bytes=MAX_CONTENT_BYTES,
            allow_truncate=True,
        )
        if raw is None:
            logger.warning("source_path %r refused by the descriptor-pinned read gate", source_path)
            return None
        if len(raw) == MAX_CONTENT_BYTES:
            logger.warning("source file %s hit MAX_CONTENT_BYTES; view is truncated", p)
        return raw
    except (OSError, ValueError) as exc:
        logger.warning("failed to read source_path %r: %s", source_path, exc)
        return None


def _try_write_source_path(
    self: ArtifactStore, source_path: str, content: str, source_root: str = ""
) -> bool:
    """Write to the source file for a file-backed artifact.

    Returns True on success, False if the path is unwritable. Caller
    proceeds to update the artifact's own storage either way — the
    snapshot remains authoritative even when the source can't be
    kept in sync.

    ``source_root`` mirrors the read side: the same recorded root that
    authorizes reads authorizes the write-back, so an edit to a linked
    project file lands in the project rather than being silently dropped.
    """
    return _source_write_outcome(self, source_path, content, source_root) == "ok"


def _source_write_outcome(
    store: ArtifactStore, source_path: str, content: str, source_root: str = "", stamp: str = ""
) -> str:
    """The write-back behind :meth:`_try_write_source_path`, with its outcome.

    Returns ``"ok"``, ``"busy"`` (another program held the file open; nothing
    was written and a later attempt may succeed) or ``"refused"``. With *stamp*,
    it writes only over the bytes the file holds at that stamp.
    """
    try:
        # Same canonicalization as the read side — `.resolve()` prevents
        # symlink-based bypass of is_sensitive_path. Writing through a
        # symlink to a sensitive file is arguably worse than reading.
        from kiro_crew.platform_compat import (
            file_held_open_elsewhere,
            names_a_verbatim_only_file,
            strip_extended_length_prefix,
        )

        resolved = Path(source_path).expanduser().resolve()
        # Written through the folded path, so a verbatim-only name is refused
        # as on the read side.
        if names_a_verbatim_only_file(resolved):
            return "refused"
        p = strip_extended_length_prefix(resolved)
        if not p.is_absolute():
            return "refused"
        if is_sensitive_path(str(p)) or as_written_refusal(
            str(p), pre_resolved=True, handed=os.path.abspath(os.path.expanduser(source_path))
        ):
            return "refused"
        # Root-confinement re-check (same set as _try_read_source_path, via
        # the single producer): a symlink swap after relocate must not allow
        # writes outside the allowed roots.
        allowed = store.allowed_source_roots(source_root)
        # Comparison stays INLINE — see allowed_source_roots() on why the
        # CodeQL sanitizer cannot be factored out.
        containing = next((r for r in allowed if p == r or p.is_relative_to(r)), None)
        within_root = containing is not None
        if not within_root:
            logger.warning(
                "source_path %r resolved outside allowed roots; refusing write",
                source_path,
            )
            return "refused"
        # Never create the file: the 'Add to artifacts' flow always links an
        # existing one.
        if not p.exists():
            return "refused"
        # Write through the descriptor-pinned helper, not by name. The
        # containment check above is on a RESOLVED path, so a symlink
        # swapped into the final component -- or into an ancestor directory
        # -- between that check and the open would land these bytes on a
        # file outside `containing`. Writing through a symlink is strictly
        # worse than reading through one, so the same fd-pinned gate the
        # read side uses applies here: O_NOFOLLOW open first, then hardlink
        # / regular-file / real-path / sensitive checks on that descriptor.
        # The engine, not its bool wrapper, so a file another program holds
        # open answers "busy" instead of reading as a refusal.
        base_hash, max_bytes = None, None
        if stamp:
            # A pending save's retry is a compare-and-swap on the bytes found at
            # the stamp, so a save the holder makes during the write wins.
            found = hooks.safe_read_file_bytes_nolink(
                str(p), within_root=str(containing), max_bytes=MAX_CONTENT_BYTES
            )
            if found is None:
                return "busy" if file_held_open_elsewhere(p) else "refused"
            if _file_stamp(source_path) != stamp:
                return "refused"
            base_hash, max_bytes = hashlib.sha256(found).hexdigest(), MAX_CONTENT_BYTES
        outcome = hooks._pinned_replace(
            str(p), content, within_root=str(containing), base_hash=base_hash, max_bytes=max_bytes
        )
        if outcome == "busy":
            logger.info("source_path %r is open in another program; not written yet", source_path)
            return "busy"
        if outcome != "ok":
            logger.warning(
                "source_path %r refused by the descriptor-pinned write gate", source_path
            )
            return "refused"
        return "ok"
    except (OSError, ValueError, hooks.FileTooLargeError) as exc:
        # FileTooLargeError: a pending retry reads the file under
        # MAX_CONTENT_BYTES, and a file past it is not an OSError.
        logger.warning("failed to write source_path %r: %s", source_path, exc)
        return "refused"


def mirror_to_source(
    store: ArtifactStore, art: Artifact, content: str, prior: str | None = None
) -> None:
    """Write *content* back to linked artifact *art*'s file and record the outcome.

    The caller holds the store lock and persists *art*. A busy file keeps the
    link and records its stamp in ``source_mirror_pending``; a file edited
    while the save was pending is never written over: the artifact demotes.
    """
    # The record holds the stamp, then (see _STAMP_UNSETTLED) "!" and the digest of the
    # text the file held at the save, when it could be read.
    pending, marked, digest = art.source_mirror_pending.partition(_STAMP_UNSETTLED)
    # Taken BEFORE the attempt, so a holder's save during it moves the stamp.
    stamp = _file_stamp(art.source_path)
    # An unsettled stamp never proves the file is as it was: a same-size edit in the
    # same write-time tick leaves it equal. It takes the bytes check below, like a
    # moved stamp, so that edit is never written over.
    unsettled = bool(marked) if pending else _is_unsettled(stamp)
    if unsettled and not pending:
        before = _try_read_source_bytes(store, art.source_path, art.source_root)
        digest = "" if before is None else _digest(before)
    if pending and (stamp != pending or unsettled):
        # The stamp moved, but the file may hold this save, the *prior* one it
        # replaces (a retry that wrote it, then failed to persist the stamp), or the
        # text it held when the save went pending.
        found = _try_read_source_bytes(store, art.source_path, art.source_root)
        from kiro_crew.platform_compat import file_held_open_elsewhere

        if found is None and file_held_open_elsewhere(Path(art.source_path).expanduser()):
            return  # still held: it cannot be told from an edit yet, so the save stays pending
        saves = (content.encode("utf-8"), (content if prior is None else prior).encode("utf-8"))
        # Raw bytes, not decoded text: two malformed-UTF-8 edits decode alike.
        if found is None or not (found in saves or (digest and _digest(found) == digest)):
            logger.warning("artifact %s: %s changed while a save waited", art.slug, art.source_path)
            _demote_to_copy(art)
            return
        digest = _digest(found)  # what the file holds now, kept if the write is still busy
        pending = stamp  # still a compare-and-swap, on the bytes at this stamp
        unsettled = _is_unsettled(stamp)
    outcome = _source_write_outcome(store, art.source_path, content, art.source_root, pending)
    if outcome == "ok":
        art.source_mirror_pending = ""
        return
    if outcome == "busy":
        art.source_mirror_pending = (pending or stamp) + (
            _STAMP_UNSETTLED + digest if unsettled else ""
        )
        return
    _demote_to_copy(art)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


#: Marks a pending stamp whose mtime was within one write-time tick of the clock when
#: taken, followed by the digest of the file's bytes then (empty when a hold kept it
#: unreadable, so a changed file there demotes and ``relocate`` re-links it).
#: shortcut: FAT keeps a 2 s tick (see acp/session_mcp.py), so 2 s covers it and the
#: finer clocks of exFAT and NTFS; a file saved that recently also takes the bytes check.
_STAMP_UNSETTLED = "!"
_STAMP_TICK_NS = 2_000_000_000


def _is_unsettled(stamp: str) -> bool:
    """True when *stamp*'s mtime is under one write-time tick old, or ahead of the clock."""
    try:
        mtime_ns = int(stamp.split(":", 1)[0])
    except ValueError:
        return False  # "unknown" never equals a later stamp anyway
    return time.time_ns() - mtime_ns < _STAMP_TICK_NS


def _file_stamp(source_path: str) -> str:
    """``mtime_ns:size`` of *source_path*, or ``"unknown"`` when it cannot be read.

    A stat needs no open handle, so it answers while another program holds the
    file. ``"unknown"`` never equals a later stamp, so a pending save whose file
    could not be stamped is never written over it.
    """
    try:
        st = os.stat(Path(source_path).expanduser())
    except (OSError, ValueError):
        return "unknown"
    return f"{st.st_mtime_ns}:{st.st_size}"


def pending_save_text(store: ArtifactStore, art: Artifact) -> str:
    """The save held in ``current.html``, exactly as the caller gave it.

    The store writes it as given, and a text-mode read would fold its ``\\r\\n``. A record
    still holding a save an earlier store wrote has no as-given mark, and its bytes keep
    that store's form, each ``\\n`` as ``os.linesep`` (see :func:`write_save_text`): undo that.
    """
    raw = store._read_bytes(store._artifact_dir(art.slug) / "current.html").decode("utf-8")
    return raw if art.source_mirror_pending_as_given else raw.replace(os.linesep, "\n")


def write_save_text(store: ArtifactStore, art: Artifact, text: str) -> bool:
    """Write the save *text* to ``current.html`` in the form :func:`pending_save_text` reads.

    While *art* holds a save an earlier store wrote (a stamp with no as-given mark), *text*
    is stored that store's way, each ``\\n`` as ``os.linesep``, and the mark stays unset:
    whichever later write fails, the record on disk names the form of these bytes. Any
    other record gets *text* as given and the mark. Returns True for the earlier form.
    """
    old_form = holds_old_form(art)
    store._write_text(
        store._artifact_dir(art.slug) / "current.html",
        text.replace("\n", os.linesep) if old_form else text,
    )
    if not old_form:
        art.source_mirror_pending_as_given = True
    return old_form


def holds_old_form(art: Artifact) -> bool:
    """True while *art* holds a save an earlier store wrote: a stamp with no as-given mark."""
    return bool(art.source_mirror_pending) and not art.source_mirror_pending_as_given


def rewrite_ended_hold(store: ArtifactStore, art: Artifact, text: str) -> None:
    """Write the save *text* to ``current.html`` as given once its earlier-form hold ended.

    Call it only after the record without the stamp is written. Until then the bytes keep
    the earlier form that the markless stamp names. Does nothing while *art* is still held.
    A failed write is logged: the copy keeps the earlier form, as that store left it.
    """
    if art.source_mirror_pending:
        return
    try:
        store._write_text(store._artifact_dir(art.slug) / "current.html", text)
    except OSError:
        logger.warning("artifact %s: could not rewrite its copy as given", art.slug, exc_info=True)


def _demote_to_copy(art: Artifact) -> None:
    # The mirror was REFUSED (read-only file, a concurrent save, a path outside
    # its root...). A live pointer would serve the file's old text back and
    # hide the edit in current.html, so the artifact owns its copy and keeps
    # source_path as provenance; the caller persists it across restarts.
    logger.warning(
        "artifact %s could not mirror to %s; keeping the artifact's own "
        "copy authoritative (source_copy_only)",
        art.slug,
        art.source_path,
    )
    art.source_copy_only = True
    art.source_mirror_pending = ""


def relocate(self: ArtifactStore, slug: str, source_path: str, source_root: str = "") -> Artifact:
    """Update the source_path (live file pointer) for an artifact.

    ``source_root`` is rewritten in lockstep — it describes the root that
    authorizes THIS ``source_path``, so carrying the previous pointer's root
    forward would leave a record claiming an authorization it does not hold.
    The default (``""``) clears it, which is correct for the relocate
    handler: it validates against the store's base root set (home / data
    home / configured relocate roots), none of which need recording.
    """
    slug = _validate_slug(slug)
    source_path = _validate_source_path(source_path)
    source_root = _validate_source_path(source_root, "source_root") if source_path else ""
    with self._lock:
        art = self._load_meta(slug)
        # A dashboard package is store-owned: ``create`` refuses a
        # ``source_path`` and ``update`` refuses converting into the kind
        # while one is kept, so this is the third door into the same state
        # and it has to be shut too. Pointing a dashboard at a file makes
        # every later get re-read the package from outside the store, past
        # the write gate -- and a revert, which recovers the live binding
        # from ``current.html``, would then write that binding into the
        # file, handing the page to whoever the stale copy named. Clearing
        # the pointer (an empty ``source_path``) stays allowed: that is the
        # direction which RESTORES store ownership.
        if source_path and art.kind == _dashboard.DASHBOARD_KIND:
            raise ArtifactValidationError(
                "a dashboard package is store-owned: kind='dashboard' takes no "
                "source_path, so it cannot be relocated onto a file"
            )
        # Clearing the stamp ends the hold: read an earlier-form save while the stamp names it.
        held = pending_save_text(self, art) if holds_old_form(art) else None
        art.source_path = source_path
        art.source_root = source_root
        # Relocate is an explicit "track THIS file" act, so it promotes a copy
        # into a live pointer; otherwise reads and edits would ignore the file.
        art.source_copy_only = False
        art.source_mirror_pending = ""
        self._write_meta(art)
        if held is not None:
            rewrite_ended_hold(self, art, held)
        return art
