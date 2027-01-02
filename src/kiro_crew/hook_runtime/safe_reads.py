"""The guarded readers: path validation, the text and byte reads, the identity
samples, the no-hardlink bounded read, the prefix sniff and the private copy.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import contextlib
import enum
import errno
import logging
import os
import stat as _stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _VALIDATED_READ_REFUSALS_LOGGED,
        MAX_FILE_BYTES,
        FileTooLargeError,
        _fd_real_path,
        _fold_extended_length_local,
        _hardlink_alias_matches,
        _is_representable_path,
        _opened_file_matches_validated_path,
        _opened_path_within_root,
        _screen_windows_links,
        bounded_read,
        caller_canonicalised,
        canonical_path_refusal,
        gate_expands_spelling,
        is_sensitive_canonical_path,
        is_sensitive_path,
        is_unc_shape,
        is_unverifiable_path_refusal,
        jsonl_util,
        logger,
        platform_compat,
        security,
        sensitive_path_refusal,
        unc_probe_allowed,
    )


class PathDecline(enum.Enum):
    """Why :func:`screen_file_path` declined a path.

    ``REFUSED`` is lasting: the same path is declined again on every later call.
    ``UNCHECKED`` is a check that did not complete, so a later call can pass.
    """

    REFUSED = "refused"
    UNCHECKED = "unchecked"


def _own_realpath(target: str) -> tuple[str, contextlib.AbstractContextManager[None]]:
    """``os.path.realpath(target)``, and the block that marks it for the gate when that is sound.

    Only a strict resolution that completes is marked. A link loop or a part that cannot be read
    stops a non-strict ``realpath`` early, and what it returns can still hold a link (on POSIX
    ``ws/loop/../d/f`` comes back as ``ws/d/f`` with ``d`` never followed), so that result is
    returned unmarked and the gate resolves it again, as it did before the mark existed.
    """
    try:
        resolved = os.path.realpath(target, strict=True)
    except OSError:
        return os.path.realpath(target), contextlib.nullcontext()
    return resolved, caller_canonicalised(resolved)


def screen_file_path(
    raw: str, *, classify_sensitive: bool = True, canonical_gate: bool = False
) -> str | PathDecline:
    """Validate and canonicalize a file path, or say why it is declined.

    Enforces: representability in the OS path layer (BEFORE any syscall sees the
    string), the Windows UNC trusted-root gate (BEFORE any resolution --
    ``realpath`` on a UNC path is itself the outbound SMB probe), the Windows
    link-target screen (a link can launder the same probe past the
    lexical UNC check), is_sensitive_path(), realpath canonicalization.
    Returns the canonical path, or a :class:`PathDecline` when it is rejected.

    The decline is :attr:`PathDecline.REFUSED` for a failed fixed check and for a
    confirmed match on the sensitive-path list. It is
    :attr:`PathDecline.UNCHECKED` when a check did not complete: a Windows link
    whose own target could not be read, or a sensitive-path check that ran out of
    time. A caller that keeps state per path (registration, pruning) can retry an
    unchecked path and keep what it has. Every caller still treats both as a
    refusal for the current call.

    Telling a sensitive-path match from a stall reads the sensitive-path list a
    second time, and only after the first reading refused. With
    ``classify_sensitive=False`` that second reading is skipped and the decline is
    :attr:`PathDecline.REFUSED`; :func:`validate_file_path` uses that form because
    it reports every decline as ``None``.

    *canonical_gate* judges the realpath with
    :func:`security.is_sensitive_canonical_path` and
    :func:`security.canonical_path_refusal`: the same gate list, answered inline
    off the event loop (no ``mc-pathres`` submission) and bounded on it.
    """
    if not raw:
        return PathDecline.REFUSED
    if not _is_representable_path(raw):
        return PathDecline.REFUSED
    if os.name == "nt":
        # Fold a ``\\?\<drive>:\...`` extended-length LOCAL path down to its
        # plain ``<drive>:\...`` spelling BEFORE any gate below.
        # ``is_unc_shape`` correctly reports ``\\?\C:\...`` as non-UNC (it names
        # a local drive, not a share), so the UNC gate lets it through -- but
        # the sensitive-path fence at the tail compares the resolved path
        # against ``$HOME``-anchored credential leaves, and the ``\\?\``-prefixed
        # spelling matches none of them, so a dashboard read of
        # ``\\?\C:\Users\<user>\.aws\credentials`` would slip the fence.
        # Normalising here makes every downstream form the fence can see -- the
        # raw string, its ``normpath``, and ``realpath`` -- the ordinary
        # ``C:\Users\...`` path, so ``is_sensitive_path`` recognises the
        # credential leaf regardless of whether ``realpath`` happens to strip
        # the prefix (it does not for a non-existent target on every CPython).
        # Only a DRIVE-absolute remainder is folded: ``\\?\UNC\...`` and every
        # other extended namespace stay untouched and UNC-shaped so the gate
        # below refuses them fail-closed. Mirrors the readlink-target ``\\?\``
        # fold later in this function.
        raw = _fold_extended_length_local(raw)
    if os.name == "nt" and is_unc_shape(raw) and not unc_probe_allowed(raw):
        return PathDecline.REFUSED
    expanded = os.path.expanduser(raw)
    target = expanded
    if os.name == "nt":
        # Anchor a relative input lexically before the walk: the walk covers
        # only the components the path itself names, while `realpath` resolves
        # the CWD's own ancestors too. `abspath` performs no filesystem or
        # network I/O (GetFullPathNameW on Windows, a string normpath on
        # POSIX) -- but it also collapses `..` lexically, which changes what
        # `realpath` returns for a `..` that crosses a symlinked component, so
        # it is scoped to this branch: on POSIX the pre-change
        # resolve-through-every-symlink semantics stay byte-identical.
        target = written = os.path.abspath(expanded)
        # The ANCHORED form -- the exact string resolved and walked below --
        # is re-screened lexically: expansion (`~` on a roaming profile) or
        # anchoring (a CWD on a UNC share) can surface a UNC shape the raw
        # text did not have, and the ancestor walk is an lstat per component,
        # so on an untrusted UNC path the walk itself would be the probe.
        # `abspath` never strips UNC-ness, so this single screen covers the
        # expanded form too. Mirrors the both-forms screening in
        # dashboard/handlers/themes_install.py::_resolve_local_source.
        if is_unc_shape(target) and not unc_probe_allowed(target):
            return PathDecline.REFUSED
        link_read_errors: list[OSError] = []
        screened = _screen_windows_links(target, link_read_errors)
        if screened is None:
            return PathDecline.UNCHECKED if link_read_errors else PathDecline.REFUSED
        target = screened
    # `realpath` consumes the SAME string the walk inspected -- resolving a
    # different form would traverse a chain the walk never saw.
    path, own = _own_realpath(target)
    # When this thread's strict resolution of *path* completed, the gate matches
    # it without a second resolution and resolves only its anchors.
    with own:
        if (is_sensitive_canonical_path if canonical_gate else is_sensitive_path)(path):
            if not classify_sensitive:
                return PathDecline.REFUSED
            # The refusal stands. Its wording says which kind it is: only a
            # confirmed match is lasting. A stall, or no refusal at all on this
            # second reading, means the first check did not complete.
            if canonical_gate:
                reason = canonical_path_refusal(path)
            else:
                reason = sensitive_path_refusal(path) or security.as_written_refusal(path)
            if reason is not None and not is_unverifiable_path_refusal(reason):
                return PathDecline.REFUSED
            return PathDecline.UNCHECKED
        if os.name == "nt":
            held = security.as_written_refusal(path, pre_resolved=canonical_gate, handed=written)
            if held is not None:
                unchecked = classify_sensitive and is_unverifiable_path_refusal(held)
                return PathDecline.UNCHECKED if unchecked else PathDecline.REFUSED
    return path


def validate_file_path(raw: str, *, canonical_gate: bool = False) -> str | None:
    """Validate and canonicalize a file path for dashboard file I/O.

    :func:`screen_file_path` with every decline returned as ``None``. Returns the
    canonical path or None if rejected.
    """
    # Passed only when set: a default call keeps the one-argument shape stand-ins take.
    if canonical_gate:
        screened = screen_file_path(raw, classify_sensitive=False, canonical_gate=True)
    else:
        screened = screen_file_path(raw, classify_sensitive=False)
    return screened if isinstance(screened, str) else None


def screen_windows_linked_ancestors(path: str | os.PathLike[str]) -> Path | None:
    r"""*path* with every linked ANCESTOR rewritten to its vetted local target.

    The shared ancestor screen for the Windows user-path gates
    (``image_artifacts``, ``acp/prompt_blocks``, ``messaging/outbound_files``,
    ``dashboard/handlers/themes``), the same screen :func:`screen_file_path`
    uses. Each linked ancestor's own reparse data is read without traversing
    it; a local drive-absolute target replaces the linked prefix and the
    result is walked again. ``None`` means refuse: a UNC share the profile does
    not allow, a device namespace, a drive- or root-relative target, a suffix
    that climbs out of the link with ``..``, an unreadable link, a chain or
    depth past the caps.

    The leaf is NOT followed, so each caller keeps its own leaf-link rule and
    applies it to the returned path. Probe the RETURNED path, never the input:
    the input still names the link, and a link swapped after this screen would
    be traversed. Callers gate on Windows; on POSIX they do not call it.
    """
    screened = _screen_windows_links(os.fspath(path), follow_leaf=False)
    return None if screened is None else Path(screened)


def safe_read_file(path: str, *, canonical_gate: bool = False) -> str:
    """Read a file after enforcing ``is_sensitive_path``.

    Canonicalizes the path (following every symlink), re-checks the RESOLVED
    target against ``is_sensitive_path`` — so a symlink pointing into ``~/.aws``
    etc. is refused through the link — then re-opens the canonical path through
    :func:`kiro_crew.jsonl_util.open_regular_nofollow` as defense-in-depth
    against a TOCTOU swap of the final component into a link after the check.
    That opener carries the refusal on Windows too, where ``O_NOFOLLOW`` does not
    exist and a plain open would resolve a junction planted at the name.
    Opening the
    already-resolved canonical path never rejects a legitimate file (its final
    component is not a symlink by construction), so this only closes the race.

    The read is bounded by ``MAX_FILE_BYTES``, the same ceiling
    :func:`safe_read_file_bytes` applies, so a path an agent can write cannot
    drive an unbounded allocation here. The ceiling is charged against every
    read rather than checked once, so a file that GROWS after the open is
    refused mid-read instead of being materialised.

    The descriptor is authorized through the opener's ``authorize`` hook rather
    than after it yields, so a descriptor this function rejects is closed having
    never been wrapped in a content reader.

    *canonical_gate* judges the canonical path with
    :func:`security.canonical_path_refusal` instead, the entry point for a reader
    that resolved the path itself: the same gate list, answered inline off the
    event loop (no ``mc-pathres`` submission per file) and bounded on it, for the
    name before the open and the opened descriptor's kernel path after it. It is
    for a bulk read on a worker thread, such as a scan of every spec in an agents
    directory, whose per-file submissions would fill the pool the loop relies on.

    Raises ``PermissionError`` if the path is sensitive, a symlink race is
    detected, or the opened node is not the regular file that was validated.
    Other read errors (missing file, permission denied, ``EFBIG`` past the
    ceiling) propagate as ``OSError`` so callers surface accurate messages — and
    so the many callers that already wrap this in ``except OSError`` degrade
    rather than crash.
    """
    resolved, own = _own_realpath(os.path.expanduser(path))
    judged = resolved
    with own:
        if canonical_gate:
            refusal = canonical_path_refusal(resolved)
        else:
            refusal = sensitive_path_refusal(resolved) or security.as_written_refusal(resolved)
        if not refusal and os.name == "nt":
            written = os.path.abspath(os.path.expanduser(path))
            held = security.as_written_refusal(
                resolved, pre_resolved=canonical_gate, handed=written
            )
            if held:
                judged, refusal = written, held
    if refusal:
        # {judged!r}, not {judged}: the judged spelling is caller/attacker
        # influenced (a symlink target is chosen by whoever wrote the link) and
        # this text reaches log records via ``exc_info`` — a raw newline in it
        # would forge a second record. The unverifiable wording is recognised by
        # its fixed prefix, which no path spelling can produce, and already
        # quotes the path; anything else is re-spelled here with the repr.
        if not is_unverifiable_path_refusal(refusal):
            refusal = f"Blocked: access to sensitive path: {judged!r}"
        raise PermissionError(refusal)

    def authorize(fd: int) -> None:
        if not _opened_file_matches_validated_path(fd, resolved, canonical_gate=canonical_gate):
            raise PermissionError(f"Blocked: opened file no longer matches safe path: {resolved!r}")
        if canonical_gate:
            return  # that check has just asked the same gate about the kernel's name
        fd_real = _fd_real_path(fd)
        if fd_real is None:
            return
        # The kernel's name for the open inode has no link left to follow.
        with caller_canonicalised(fd_real):
            if is_sensitive_path(fd_real):
                raise PermissionError(f"Blocked: opened sensitive path: {fd_real!r}")

    try:
        with jsonl_util.open_regular_nofollow(
            resolved, max_bytes=MAX_FILE_BYTES, authorize=authorize
        ) as handle:
            data = handle.read()
    except PermissionError:
        raise
    except OSError as exc:
        # ELOOP on the canonical (symlink-free) path means a concurrent TOCTOU
        # swap of the final component into a symlink — refuse it.
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise PermissionError(f"Blocked: refusing to follow symlink at {resolved!r}") from exc
        # EINVAL is shared, so only the opener's own refusal may be remapped this way.
        if exc.errno == errno.EINVAL and exc.strerror == jsonl_util.NOT_REGULAR_FILE:
            raise PermissionError(
                f"Blocked: opened file no longer matches safe path: {resolved!r}"
            ) from exc
        raise
    # Text mode collapsed these on the way out; decoding bytes does not.
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def safe_read_file_bytes(raw: str) -> bytes | None:
    """Read file bytes through centralized is_sensitive_path() enforcement.

    ``validate_file_path`` already canonicalizes via ``realpath`` (following
    symlinks) and rejects sensitive resolved targets, so a workspace symlink
    into ``~/.aws`` etc. is refused before any read.  The final open goes through
    :func:`kiro_crew.platform_compat.open_file_no_reparse` as defense-in-depth
    against a TOCTOU swap of the final component into a link after the check —
    a refusal that holds on Windows as well, where ``O_NOFOLLOW`` does not exist.

    Before reading, the opened descriptor must be a regular file whose kernel
    path still matches the canonical name validated above and is not sensitive.
    This also refuses an ancestor-directory swap. Comparison is lexical except
    for a macOS case-only mismatch, which requires a no-follow walk back to the
    held inode. Resolving the original name again could authorize a swap.

    Returns file content as bytes, or None if path is rejected or unreadable.
    """
    path = validate_file_path(raw)
    if path is None:
        return None

    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except OSError as exc:
        # An MCP registry still being saved is not an unreadable one.
        if isinstance(exc, BlockingIOError) and os.path.basename(path) == "mcp.json":
            raise
        return None
    try:
        if not _opened_file_matches_validated_path(fd, path):
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = bounded_read(fh, MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise FileTooLargeError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB safety cap")
        return data
    except OSError:
        return None
    finally:
        os.close(fd)


def safe_file_identity(
    raw: str, *, hold: contextlib.ExitStack | None = None
) -> tuple[int, int, int, int] | None:
    """``(st_dev, st_ino, st_mtime_ns, st_size)`` of a file, through the same gate as a read.

    Every call screens the path afresh with :func:`validate_file_path` -- no
    admission is remembered between calls, because a link swapped in after one
    screen must not be followed by the next sample -- and takes the identity
    from a descriptor opened by
    :func:`kiro_crew.platform_compat.open_file_no_reparse`, never from a
    name-based ``stat`` that would follow a junction to an attacker-chosen UNC
    target. The descriptor must still be the regular file the screen
    validated, exactly as :func:`safe_read_file_bytes` requires before it reads.

    With *hold* on POSIX, that descriptor stays open and its close goes onto
    *hold*. A POSIX filesystem may give a freed inode's number to the next file
    it creates, and a save in the same timestamp tick with the same size then
    yields an EQUAL identity for a different file; an open descriptor keeps the
    inode allocated, so no file that replaces this one can share its number
    while *hold* lives. Windows ignores *hold*: its file ids carry a sequence
    number that moves when a record is reused, and an open handle there can
    make a writer's replace of the file fail.

    Returns ``None`` when the file does not exist. Raises ``PermissionError``
    when the path is refused or the opened descriptor does not match it, and
    ``OSError`` for any other failure to open.
    """
    path = validate_file_path(raw)
    if path is None:
        raise PermissionError("Blocked: file path was refused")
    try:
        # lstat never follows the final component, so absence is known before
        # anything is opened -- the same probe order safe reads use.
        os.lstat(path)
    except FileNotFoundError:
        return None
    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except FileNotFoundError:
        return None
    held = False
    try:
        if not _opened_file_matches_validated_path(fd, path):
            raise PermissionError("Blocked: opened file no longer matches safe path")
        st = os.fstat(fd)
        if hold is not None and platform_compat.IS_POSIX:
            hold.callback(os.close, fd)
            held = True
        return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    finally:
        if not held:
            os.close(fd)


def _identity_gate_path(raw: str, canonical_gate: bool) -> str | None:
    """:func:`validate_file_path` for the two inode-identity helpers below.

    With *canonical_gate*, the canonical gate's verdict stands only for a path that is
    its own strict realpath and not a spelling the gate expands. A strict resolution
    that did not complete leaves a non-strict result that can still hold a link, an
    expansion names another path, and these helpers have no opened-descriptor check to
    catch either, so such a path is judged again by the bounded gate.
    """
    if not canonical_gate:
        return validate_file_path(raw)
    path = validate_file_path(raw, canonical_gate=True)
    if path is None:
        return None
    if not gate_expands_spelling(path):
        try:
            if os.path.realpath(path, strict=True) == path:
                return path
        except OSError:
            pass
    return validate_file_path(raw)


def safe_read_file_bytes_with_identity(
    raw: str, allowed_identities: set[tuple[int, int]], *, canonical_gate: bool = False
) -> bytes | None:
    """Read file bytes, authorizing the OPENED descriptor by inode identity.

    Like :func:`safe_read_file_bytes`, but closes the authorize-then-read TOCTOU
    window for callers that keep a filesystem allowlist. The file is opened ONCE
    through :func:`kiro_crew.platform_compat.open_file_no_reparse`, which refuses a
    link at the final component on every platform, and the ``fstat`` identity
    ``(st_dev, st_ino)`` of that
    very descriptor MUST be in ``allowed_identities`` before any bytes are
    returned. Because authorization and read share one descriptor, a symlink- or
    directory-swap slipped in between ``realpath`` and ``open`` cannot substitute
    an unauthorized file — its inode is not in the allowlist. ``validate_file_path``
    still rejects sensitive resolved targets (``~/.aws`` …) up front, so
    all filesystem reads stay funnelled through this centralized chokepoint.

    Returns bytes on success. Raises :class:`PermissionError` when the opened
    inode is not allowlisted or a final-component link swap is detected
    (reported as ``ELOOP``), and :class:`FileTooLargeError` when the file
    exceeds ``MAX_FILE_BYTES``. Returns ``None`` when the path is rejected by
    :func:`validate_file_path` or is otherwise unreadable.

    *canonical_gate* judges the realpath :func:`validate_file_path` computes with
    :func:`security.is_sensitive_canonical_path`, inline off the event loop, when that
    realpath is its own strict resolution and not a spelling the gate expands
    (:func:`_identity_gate_path`). Its caller is the dashboard's chat-document save.
    """
    path = _identity_gate_path(raw, canonical_gate)
    if path is None:
        return None

    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise PermissionError(f"Blocked: refusing to follow symlink at {path!r}") from exc
        return None
    try:
        st = os.fstat(fd)
        if not _stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) not in allowed_identities:
            raise PermissionError("Blocked: file is not in the authorized set")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = bounded_read(fh, MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise FileTooLargeError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB safety cap")
        return data
    finally:
        os.close(fd)


def stat_identity(raw: str, *, canonical_gate: bool = False) -> tuple[int, int] | None:
    """Return ``(st_dev, st_ino)`` of a file through the sensitive-path gate.

    Metadata-only companion to :func:`safe_read_file_bytes_with_identity` for
    callers that must build an inode allowlist from LLM-influenced paths without
    reading content. ``validate_file_path`` canonicalizes via ``realpath`` and
    rejects sensitive resolved targets, so a path that resolves into ``~/.aws``
    etc. is refused (returns ``None``) rather than ``stat``'d — keeping all
    LLM-path filesystem access funnelled through this centralized chokepoint.

    Returns ``(dev, ino)`` or ``None`` if the path is rejected or unstattable.
    *canonical_gate* is as for :func:`safe_read_file_bytes_with_identity`.
    """
    path = _identity_gate_path(raw, canonical_gate)
    if path is None:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _note_validated_read_refusal(reason: str, nlink: int) -> None:
    """Log which test of :func:`safe_read_file_bytes_nolink` refused the opened file.

    Once per *reason* per process, since the read floor runs per file, and counted only
    while DEBUG is on, so turning it on later still shows each reason. The reason word
    and the link count only: never the path, a name or the content.
    """
    if reason in _VALIDATED_READ_REFUSALS_LOGGED or not logger.isEnabledFor(logging.DEBUG):
        return
    _VALIDATED_READ_REFUSALS_LOGGED.add(reason)
    logger.debug("validated read refused: reason=%s nlink=%d", reason, nlink)


def safe_read_file_bytes_nolink(
    raw: str,
    within_root: str | None = None,
    *,
    max_bytes: int | None = None,
    allow_truncate: bool = False,
    within_root_is_canonical: bool = False,
    admit_hardlinked: Callable[[str, bytes], bool] | None = None,
    canonical_gate: bool = False,
    opened_path_allowed: Callable[[str], bool] | None = None,
) -> bytes | None:
    """Like :func:`safe_read_file_bytes` but also rejects hardlinked inodes.

    Staging must pin its hardlink check to the SAME inode it reads.
    A caller that lstat()s the path and then opens it by name leaves a race
    window where the file is swapped for a hardlink to a sensitive file
    (e.g. ``~/.aws/config``) between the check and the open. Here the open
    happens first, refusing a link at the final component, then ``fstat()`` on
    the descriptor —
    the inode that is validated is exactly the inode that is read:
    ``st_nlink > 1`` or a non-regular file type is rejected.

    When ``within_root`` is given, the OPENED descriptor's real path
    (via ``/proc/self/fd`` on Linux, ``fcntl.F_GETPATH`` on macOS, or
    ``GetFinalPathNameByHandleW`` on Windows) must resolve inside that root and
    must not be sensitive. Refusing the link only guards the
    FINAL path component — a nested directory swapped for a symlink between
    the tree walk and the open would silently escape the approved tree. The
    fd-path check is pinned to the inode actually opened, so no check-to-use
    window remains. If the fd's real path cannot be determined, fail closed.
    ``within_root_is_canonical`` preserves a caller's already-resolved admission
    root literally, so replacing that directory with a link cannot redefine it.

    ``admit_hardlinked`` is the one opt-in exception to the hardlink refusal, and
    it is decided on CONTENT, never on the link count alone. A hardlinked inode
    still passes every other check here (regular file, opened-path identity,
    containment, sensitive path, size cap); then the callback receives the
    validated path and the exact bytes read from the descriptor, and only a
    ``True`` answer returns them. Without it, ``st_nlink > 1`` is refused as
    before.

    *canonical_gate* judges the realpath this function computes and the opened
    descriptor's kernel path with :func:`security.is_sensitive_canonical_path`,
    as :func:`safe_read_file` does: inline off the event loop, bounded on it, the
    same gate list either way. Its caller is ``agent_capabilities._read_spec``, the
    spec read behind the member start and the Capabilities pane.

    *opened_path_allowed* is a caller's own policy question asked of the OPENED
    descriptor's real path, after containment and the sensitive-path check and
    before any byte is read; a ``False`` answer, or a path that cannot be named,
    refuses the read. Asked of the descriptor rather than of a resolved name, so a
    link swapped between the caller's own check and this open cannot pass it.

    That final-component refusal comes from
    :func:`kiro_crew.platform_compat.open_file_no_reparse`, not from an
    ``O_NOFOLLOW`` flag, because the flag does not exist on Windows:
    ``getattr(os, "O_NOFOLLOW", 0)`` is ``0`` there, so a plain ``os.open``
    resolves a junction at the name and this chokepoint would hold one fewer
    guarantee on one platform than the paragraph above claims. ``CreateFileW``
    with ``FILE_FLAG_OPEN_REPARSE_POINT`` opens the reparse point AS ITSELF and
    the helper reports ``ELOOP``, which is what POSIX reports for the same
    shape, so the open is one operation with one contract everywhere.

    Returns file content as bytes, or None if the path is rejected,
    hardlinked, non-regular, escaping ``within_root``, or unreadable.
    """
    # Callers that pass an explicit limit own the higher-level bound (for
    # example, the importer's trusted 64 MiB SQLite snapshot cap). Keep the
    # default cap for general reads, but do not silently narrow a documented
    # caller-specific limit back to 50 MiB.
    read_limit = MAX_FILE_BYTES if max_bytes is None else max_bytes
    if read_limit < 0:
        raise ValueError("max_bytes must be non-negative")
    # As in validate_file_path, the keyword is passed only when set.
    if canonical_gate:
        path = validate_file_path(raw, canonical_gate=True)
    else:
        path = validate_file_path(raw)
    if path is None:
        return None
    sensitive = is_sensitive_canonical_path if canonical_gate else is_sensitive_path

    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        hardlinked = st.st_nlink > 1
        if not _stat.S_ISREG(st.st_mode):
            _note_validated_read_refusal("not_regular", st.st_nlink)
            return None
        if hardlinked and admit_hardlinked is None:
            _note_validated_read_refusal("hardlink_not_admitted", st.st_nlink)
            return None
        if canonical_gate:
            matched = _opened_file_matches_validated_path(fd, path, canonical_gate=True)
        else:
            matched = _opened_file_matches_validated_path(fd, path)
        if not matched:
            if logger.isEnabledFor(logging.DEBUG):
                # The check folds three tests into one answer; ask the kernel's name
                # again, only for the log line, to say which one refused.
                opened = _fd_real_path(fd)
                reason = "fd_path_unknown" if opened is None else "name_mismatch"
                if opened is not None and sensitive(opened):
                    reason = "sensitive"
                _note_validated_read_refusal(reason, st.st_nlink)
            return None
        if within_root is not None:
            fd_real = _fd_real_path(fd)
            if fd_real is None:
                _note_validated_read_refusal("fd_path_unknown", st.st_nlink)
                return None  # cannot verify containment -> fail closed
            if hardlinked and _hardlink_alias_matches(fd, path, fd_real):
                # The kernel named a sibling link (outside the root, for an
                # installed file linked into the skills tree); the witness walk
                # proved *path* holds this inode, so containment is judged on it.
                # A sibling under a sensitive path still refuses the read.
                if sensitive(fd_real):
                    _note_validated_read_refusal("sensitive", st.st_nlink)
                    return None
                fd_real = path
            if not _opened_path_within_root(
                fd_real, within_root, root_is_canonical=within_root_is_canonical
            ):
                _note_validated_read_refusal("outside_root", st.st_nlink)
                return None  # opened inode escapes the approved tree
            if sensitive(fd_real):
                _note_validated_read_refusal("sensitive", st.st_nlink)
                return None
        if opened_path_allowed is not None:
            opened_real = fd_real if within_root is not None else _fd_real_path(fd)
            if opened_real is None or not opened_path_allowed(opened_real):
                _note_validated_read_refusal("not_allowed", st.st_nlink)
                return None
        # closefd=False: a read that raises must not leave ``finally`` closing a
        # number fdopen already closed, which another thread may have reused.
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = bounded_read(fh, read_limit + 1)
        if len(data) > read_limit:
            # ``allow_truncate`` is for callers whose contract is "show as much
            # as fits" rather than "refuse oversize" -- the artifact store
            # displays a truncated view of a large linked file. The memory bound
            # is unaffected: at most ``read_limit + 1`` bytes were ever read.
            # An admitted hardlink is judged on its WHOLE content, so it is
            # never handed back as a prefix the admission did not see.
            if allow_truncate and not hardlinked:
                return data[:read_limit]
            # In bytes: a caller cap under 1 MiB would print as "0 MB". The
            # stat size can lag a file still growing, so the read is a floor.
            size = max(st.st_size, len(data))
            raise FileTooLargeError(
                f"File is {size:,} bytes, over the {read_limit:,}-byte safety cap", size=size
            )
        if hardlinked and not (admit_hardlinked is not None and admit_hardlinked(path, data)):
            _note_validated_read_refusal("hardlink_not_admitted", st.st_nlink)
            return None
        return data
    except OSError:
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def safe_read_prefix(
    raw: str,
    n: int,
    *,
    refuse: Callable[[str], bool] | None = None,
    canonical_gate: bool = False,
) -> bytes | None:
    """Read the first *n* bytes of a file through the sensitive-path gate.

    Like :func:`safe_read_file_bytes` but reads only a bounded prefix, for
    magic-byte / format sniffing of large binaries that exceed
    ``MAX_FILE_BYTES`` (e.g. the ~100 MB kiro-cli binary). ``validate_file_path``
    canonicalizes via ``realpath`` (following symlinks) and rejects sensitive
    resolved targets, so a symlink pointing into ``~/.aws`` etc. is refused
    before any read. The open goes through
    :func:`kiro_crew.platform_compat.open_file_no_reparse` as TOCTOU defense
    against a final-component link swap after the check — a refusal that holds on
    Windows too, where ``O_NOFOLLOW`` does not exist.

    *refuse*, when given, is asked about the descriptor's kernel path after the
    open, so a caller's own fence judges the file actually read, never an
    earlier resolution a link swap could have moved.

    *canonical_gate* judges the realpath this function computes and the opened
    descriptor's kernel path with :func:`security.is_sensitive_canonical_path`,
    as :func:`safe_read_file_bytes_nolink` does.

    Returns up to *n* bytes, or None if the path is rejected or unreadable.
    """
    if n <= 0:
        return b""
    # As in validate_file_path, the keyword is passed only when set.
    if canonical_gate:
        path = validate_file_path(raw, canonical_gate=True)
    else:
        path = validate_file_path(raw)
    if path is None:
        return None
    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True)
    except OSError:
        return None
    try:
        if canonical_gate:
            matched = _opened_file_matches_validated_path(fd, path, canonical_gate=True)
        else:
            matched = _opened_file_matches_validated_path(fd, path)
        if not matched:
            return None
        if refuse is not None:
            opened = _fd_real_path(fd)
            if opened is None or refuse(opened):
                return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(n)
    except OSError:
        return None
    finally:
        os.close(fd)


def safe_copy_file_nolink(
    raw: str,
    dest_dir: str,
    *,
    links_only: bool = False,
    refuse: Callable[[str], bool] | None = None,
) -> str | None:
    """Copy a file into *dest_dir* with the full descriptor-pinned validation
    chain; return the private copy's path, or None if the source is rejected.

    For large binaries (media files) that libraries must consume BY PATH from
    a subprocess: the bytes are streamed from the vetted descriptor into a
    freshly created 0600 temp file inside *dest_dir*, so downstream readers
    never touch the caller-influenced original path again.

    Validation mirrors :func:`safe_read_file_bytes_nolink`: open first, refusing a
    link at the final component, then ``fstat()`` on the descriptor (regular file,
    ``st_nlink == 1``), then the OPENED descriptor's real path (via
    ``/proc/self/fd`` on Linux, ``fcntl.F_GETPATH`` on macOS,
    ``GetFinalPathNameByHandleW`` on Windows) must not be sensitive. Refusing the
    link only guards the FINAL path component — an ancestor directory swapped for a
    symlink between validation and open would otherwise reach a sensitive file. The
    fd-path check is pinned to the inode actually opened and copied, so no
    check-to-use window remains. If the fd's real path cannot be determined, fail
    closed.

    The open goes through :func:`kiro_crew.platform_compat.open_file_no_reparse`
    because this function copies BYTES with a raw ``os.read``, and both halves of
    that matter on Windows: ``O_NOFOLLOW`` does not exist there, so a plain
    ``os.open`` follows a reparse point at the name AND hands back a CRT descriptor
    in text mode, which truncates a binary payload at its first ``0x1A``. Media
    files — what this function exists for — are exactly the payloads that carry one.

    *links_only* (Windows only) refuses only a reparse point that is a link, so a
    regular file carrying another tag (a cloud-files placeholder) opens: the read a
    person-chosen file such as an upload needs. A link or junction is still refused.

    *refuse* is a caller's own extra fence, asked about the same OPENED real path as
    the sensitive-path check, so a folder swapped for a link after the caller's
    check cannot carry the copy past it.
    """
    opened = open_file_nolink(raw, links_only=links_only, refuse=refuse)
    if opened is None:
        return None
    fd, fd_real = opened
    tmp_path: str | None = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix=".safe-copy-", suffix=os.path.splitext(fd_real)[1], dir=dest_dir
        )
        with os.fdopen(tmp_fd, "wb") as out:
            while chunk := os.read(fd, 1 << 20):
                out.write(chunk)
        return tmp_path
    except OSError:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
        return None
    finally:
        os.close(fd)


def open_file_nolink(
    raw: str,
    *,
    links_only: bool = False,
    refuse: Callable[[str], bool] | None = None,
) -> tuple[int, str] | None:
    """:func:`safe_copy_file_nolink`'s open, for a reader that streams: the vetted
    descriptor, which the caller closes, and the real path it opened, or ``None``."""
    path = validate_file_path(raw)
    if path is None:
        return None
    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True, links_only=links_only)
    except OSError:
        return None
    vetted = False
    try:
        st = os.fstat(fd)
        if st.st_nlink > 1 or not _stat.S_ISREG(st.st_mode):
            return None
        fd_real = _fd_real_path(fd)
        if fd_real is None:
            return None  # cannot verify what was opened -> fail closed
        with caller_canonicalised(fd_real):
            if is_sensitive_path(fd_real):
                return None
        if refuse is not None and refuse(fd_real):
            return None
        vetted = True
        return fd, fd_real
    except OSError:
        return None
    finally:
        if not vetted:
            os.close(fd)
