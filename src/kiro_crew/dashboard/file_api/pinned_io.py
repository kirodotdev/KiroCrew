"""Descriptor-checked file access: the no-follow open, the checked open the readers share, the text read, the project-relative resolve and the pinned write."""

from __future__ import annotations

import contextlib
import errno
import ntpath
import os
import stat as _stat_mod
from pathlib import PurePath
from typing import TYPE_CHECKING, BinaryIO, NamedTuple

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.files import (
        _FILE_BUSY_ERROR,
        _FILE_KINDS_MAX_PATHS,
        _FILE_READ_BINARY_EXTS,
        _FILE_READ_SNIFF_BYTES,
        _UNC_PATH_REFUSED_ERROR,
        MEMORY_DB_FILE,
        SQLITE_SIDECAR_SUFFIXES,
        AliasCheckUnavailable,
        _library_and_task_store,
        _path_probe_stall_key,
        _PathProbeBusy,
        _probe_busy_response,
        _probe_request_path,
        _refuse_if_unverified,
        _run_path_probe,
        _sel,
        _unc_path_refused,
        atomic_write,
        bounded_read,
        config_dir,
        credential_alias_refused,
        is_picture_name,
        is_sensitive_path,
        logger,
        open_access_control_source,
        pinned_fs,
        pinned_parent_replace_supported,
        platform_compat,
        read_bounded_json,
        require_owner_dashboard_request,
        sandbox_plan,
        space_variant_sibling,
    )


def _open_rb_nofollow(path: str) -> int:
    """Open *path* read-only in binary, refusing symlinks, on every platform.

    *path* is the validated, canonical path. Where the platform can walk a
    directory chain by descriptor (``pinned_fs.supports_pinned_walk``), the
    open goes through that chain, as the pinned write in this module does:
    each directory of the parent is opened with ``O_NOFOLLOW`` relative to the
    one before it, and the final name relative to the last one, also
    ``O_NOFOLLOW``. The open therefore reaches the file through the
    directories the sensitive-path check judged; a directory swapped for a
    link since then fails with ``ELOOP``, the errno a final name that became a
    link gives. Opening a directory needs read permission, where the by-name
    open needs only search permission, so when the permissions refuse the
    walk the file is opened by name as before. That descriptor's kernel path
    (``pinned_fs.fd_real_path``) is then judged by the same checks when it is
    not *path*, and a protected file is refused with ``ELOOP`` too; a kernel
    path that cannot be read is answered as before.

    Without that walk, POSIX gets ``O_NOFOLLOW`` on the final name, so the
    kernel fails the open with ``ELOOP`` when that name is a symlink and it has
    no check-then-open race. Windows has no ``O_NOFOLLOW`` (referencing it
    raises AttributeError, turning every read into an HTTP 500), so there the
    guard is a pre-open ``lstat``: reject symlinks and any reparse point
    (junctions included) with the same ``ELOOP`` errno the POSIX branch
    produces, keeping callers' error handling identical. The window between
    lstat and open is acceptable defence-in-depth there -- path containment
    was already enforced by the caller's validation, and creating a symlink
    on Windows requires elevated or developer-mode privileges.

    The Windows open is ``platform_compat.open_file_for_shared_read``, not the
    CRT ``os.open``: the CRT grants no ``FILE_SHARE_DELETE``, and Word and
    Excel hold every open document with delete access, so a CRT open of a
    document open in either is a sharing violation. Granting delete sharing
    leaves the guard as it was: the guard is the ``lstat`` above, the window
    after it is the same, and another program renaming or deleting the name
    cannot change which file this descriptor reads. The helper opens in
    binary, so the CRT does not text-mode translate the bytes.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow and pinned_fs.supports_pinned_walk():
        try:
            return pinned_fs.open_in_pinned_parent(
                os.path.dirname(path),
                os.path.basename(path),
                flags=os.O_RDONLY | nofollow,
                mode=0,
                what="file",
            )
        except pinned_fs.PinnedPathRefusal as exc:
            raise OSError(errno.ELOOP, "a directory on the way changed", path) from exc
        except PermissionError:
            # A directory on the way allows search but not read: the walk is
            # refused and the by-name open is not. (A file that cannot be read
            # fails that open too, as before.)
            pass
        fd = os.open(path, os.O_RDONLY | nofollow)
        try:
            real = pinned_fs.fd_real_path(fd)
            if real is not None and real != path:
                if _is_live_store_file(real) or is_sensitive_path(real):
                    _refuse_if_unverified(real)
                    raise OSError(errno.ELOOP, "the open reached another file", path)
        except BaseException:
            os.close(fd)
            raise
        return fd
    if nofollow:
        return os.open(path, os.O_RDONLY | nofollow)
    st = os.lstat(path)
    if _stat_mod.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) != 0:
        raise OSError(errno.ELOOP, "symlinks not allowed", path)
    return platform_compat.open_file_for_shared_read(path)


def _is_live_store_file(path: str) -> bool:
    """Whether *path* is a database the gateway holds open, or one of its SQLite sidecars.

    Those are the Global V1 ``memory.db`` on every platform, plus the Knowledge
    library and task store on POSIX. Closing ANY descriptor of a file releases
    every POSIX record lock the process holds on it.
    SQLite locks the database and its ``-shm`` that way, so one plain open and close
    here leaves the store writing with no lock another process can see; that
    process's next close may delete the ``-wal`` the store still writes through, and
    the database splits. Compared by file identity, so a case variant of the name on
    a case-insensitive volume is the same file. Named stores need no check:
    ``memory_stores/`` is on the sensitive-path floor.
    """
    try:
        target = os.stat(path)
    except OSError:
        return False
    home = config_dir()
    stores = [home / MEMORY_DB_FILE]
    if platform_compat.IS_POSIX:
        # Windows closes do not drop these locks; avoid probing a library link
        # there, which could resolve to a network share on every file view.
        stores.extend(_library_and_task_store(home))
    for store in stores:
        for suffix in ("", *SQLITE_SIDECAR_SUFFIXES):
            with contextlib.suppress(OSError):
                if os.path.samestat(target, os.stat(f"{store}{suffix}")):
                    return True
    return False


class _TextRead(NamedTuple):
    """The outcome of one :func:`_read_request_path` transaction.

    ``kind`` is the verdict the endpoint maps onto its status and audit outcome:
    ``invalid`` (validation refused), ``dir`` / ``missing`` (nothing to read),
    ``file`` (``content`` is the capped text), ``busy`` (another program holds
    the file without sharing it) or ``read_failed``. ``path`` is the
    validated path, or ``""`` for ``invalid`` -- the raw input is the caller's to
    log, as before. ``lossy`` says the UTF-8 decode had to substitute
    replacement characters, so ``content`` is not the file as written.
    """

    kind: str
    path: str
    content: str
    lossy: bool = False


def _read_request_path(raw: str, read_cap: int, *, space_variant: bool = False) -> _TextRead:
    """Validate, no-follow open and read a request path in ONE transaction.

    Blocking; callers run it on a worker thread. It exists because validating in
    one hop and opening in another is a symlink TOCTOU: between the two, the
    validated name can be replaced with a link into a location the validator
    would have refused, and a bare ``open`` then follows it. Whether the hops are
    two ``await``s or two statements, only ONE transaction closes that window.

    The transaction is :func:`_open_checked_file` -- the file API's own
    open-and-check prefix, shared with file-raw, file-download, file-stream and
    file-sheet -- not a copy of it. That is the point: a later hardening fix to
    the prefix reaches this endpoint too, which a hand-rolled second copy would
    silently miss. Its ``is_sensitive_path`` rung is a re-check rather than a new
    gate here, because ``validate_file_path`` already applies that predicate; its
    ``except ValueError`` fold (an embedded NUL) is the prefix's decision for
    every adopter, and this endpoint now inherits it instead of answering that
    input differently from its four siblings.

    What stays endpoint POLICY, per the prefix's own contract: the ``isdir``
    probe, because a READ distinguishes a directory from a missing path in its
    404 (it runs inside the transaction for the same reason the open does), and
    the bounded byte snapshot used for both the binary verdict and text decode.
    One snapshot prevents an in-place rewrite between two reads from pairing a
    text verdict with binary bytes. The snapshot is ``read_cap * 4`` bytes (a
    UTF-8 character is at most four bytes), decoded whole and sliced to
    ``read_cap`` CHARACTERS, so multi-byte content does not mis-set
    ``X-Truncated`` and a character split at the byte bound can only fall
    beyond the slice. A file that itself ends mid-codepoint decodes to a
    trailing U+FFFD, exactly as it did before this change.

    Pass ``read_cap`` 0 for the verdict only: HEAD answers from the stat and must
    open nothing.
    """
    if read_cap <= 0:
        probe = _probe_request_path(raw)
        if not probe.path:
            return _TextRead("invalid", "", "")
        if space_variant and not probe.is_file and not probe.is_dir:
            # The narrow-space retry of file-raw, so a picture's chip names the
            # file its thumbnail is served from. The probe opens nothing, so the
            # candidate takes the refusals the GET's prefix makes before its open.
            found = _space_variant_probe(probe.path, raw)
            if found is not None:
                return _TextRead("file", found, "")
        if probe.is_file:
            return _TextRead("file", probe.path, "")
        return _TextRead("dir" if probe.is_dir else "missing", probe.path, "")
    # log_open_failure=False: this endpoint's own handler logs the one traceback
    # for a failed read, so the prefix must not write a second.
    checked = _open_checked_file(raw, tool_name="file_read", log_open_failure=False)
    if isinstance(checked, _OpenDenied):
        if checked.code == "not_found":
            # The prefix answers "not a regular file"; which kind it is belongs
            # to this endpoint, and the probe stays inside the transaction.
            return _TextRead("dir" if os.path.isdir(checked.path) else "missing", checked.path, "")
        if checked.code in ("invalid_path", "sensitive_path"):
            return _TextRead("invalid", "", "")
        if checked.code == "file_busy":
            return _TextRead("busy", checked.path, "")
        # symlink_refused (a component of the path became a link inside this
        # transaction), read_failed, file_too_large: the read did not happen.
        return _TextRead("read_failed", checked.path, "")
    # Binary BY FORMAT, decided before any byte is decoded: a NUL-free binary
    # (a GNU thin `.a` holds only ASCII member references) would otherwise read
    # as text and open an editable buffer that a save turns into corruption.
    if PurePath(checked.path).suffix.lower() in _FILE_READ_BINARY_EXTS:
        with contextlib.suppress(Exception):
            checked.file.close()
        return _TextRead("binary", checked.path, "")
    try:
        # Read one bounded byte snapshot for both the binary verdict and the
        # content. Two descriptor reads would let an in-place rewrite pair a
        # text verdict from the sniff with binary bytes from the later decode.
        # The decode is deliberately lossy (``errors="replace"``), which is
        # right for a text file with one bad byte and actively wrong for a .zip
        # or a .sqlite. The sniff is what catches a binary with NO extension, so
        # it runs even though the check above already answered every known one.
        with contextlib.closing(checked.file):
            data = checked.file.read(read_cap * 4)
        if b"\x00" in data[:_FILE_READ_SNIFF_BYTES]:
            return _TextRead("binary", checked.path, "")
        try:
            return _TextRead("file", checked.path, data.decode("utf-8")[:read_cap])
        except UnicodeDecodeError:
            # A text file the UTF-8 decode cannot render faithfully -- Latin-1,
            # one stray byte, a codepoint split at the snapshot bound. The
            # replacement characters make this body NOT the file as written,
            # and the viewer must know before it offers the body as a copy.
            return _TextRead(
                "file", checked.path, data.decode("utf-8", errors="replace")[:read_cap], True
            )
    except OSError:
        with contextlib.suppress(Exception):
            checked.file.close()
        return _TextRead("read_failed", checked.path, "")


class _OpenDenied(NamedTuple):
    """A refusal from :func:`_open_checked_file`: why, and the path to log.

    ``code`` uses the machine vocabulary the streaming endpoint already
    exposes (``invalid_path`` / ``sensitive_path`` / ``not_found`` /
    ``symlink_refused`` / ``file_too_large`` / ``file_busy`` /
    ``read_failed``); each adopter
    maps it onto its own SEL outcome and response body, which is where the
    endpoints legitimately differ. ``path`` is the raw input for
    ``invalid_path`` (validation produced nothing) and the validated path
    otherwise -- exactly what each adopter logs today.
    """

    code: str
    path: str


class _CheckedFile(NamedTuple):
    """A successful :func:`_open_checked_file`: the checked open file.

    ``size`` is the fstat size of THIS fd -- authoritative for a streaming
    caller that must announce a length, advisory for whole-read callers
    whose bounded read is their own size guard.
    """

    path: str
    file: BinaryIO
    size: int


def _open_checked_file(
    raw_path: str,
    *,
    tool_name: str,
    fstat_cap: int | None = None,
    log_open_failure: bool = True,
    space_variant: bool = False,
) -> _CheckedFile | _OpenDenied:
    """The open-and-check half of the file-serving security prefix, with the narrow-space retry.

    Runs :func:`_open_checked_file_once` on *raw_path*. When that answers
    ``not_found`` and nothing at all is at the checked path, it asks
    :func:`space_variant_sibling` for the one entry in the same folder whose name
    matches once U+202F and U+00A0 read as a plain space (a macOS screenshot's
    name, retyped), and runs that name through the whole check again, from
    validation on, exactly as if it had been typed. The validated name must be
    the listed entry itself, so an entry swapped for a link after the listing is
    not followed out of the folder. Only a served file replaces
    the first answer: a missing, refused or unreadable candidate leaves the typed
    path's own ``not_found``, so the answer tells a caller nothing about what the
    folder holds. A refused typed path is answered before any folder is listed.

    The retry runs only with *space_variant*, which only ``/api/file-raw`` (a
    picture's bytes) passes. Every other caller keeps the typed name, so an
    editor buffer, a watch, a diff side or a save never binds to another file.
    """
    checked = _open_checked_file_once(
        raw_path, tool_name=tool_name, fstat_cap=fstat_cap, log_open_failure=log_open_failure
    )
    if not space_variant or not isinstance(checked, _OpenDenied) or checked.code != "not_found":
        return checked
    candidate = _space_variant_candidate(checked.path, raw_path)
    if candidate is None:
        return checked
    try:
        found = _open_checked_file_once(
            candidate, tool_name=tool_name, fstat_cap=fstat_cap, log_open_failure=log_open_failure
        )
    except _PathProbeBusy:
        # The candidate's check could not finish: answered as the typed path, so a
        # 503 never says that a sibling exists.
        return checked
    if not isinstance(found, _CheckedFile):
        return checked
    if not _same_checked_path(found.path, candidate):
        # The entry became a link after it was listed: its target was judged away
        # from the folder the typed path was checked in, so it is not served.
        with contextlib.suppress(Exception):
            found.file.close()
        return checked
    return found


def _same_checked_path(checked: str, candidate: str) -> bool:
    return os.path.normcase(checked) == os.path.normcase(candidate)


def _space_variant_candidate(path: str, raw: str) -> str | None:
    """The sibling :func:`_open_checked_file` and the probe retry, or ``None``.

    *path* is the checked spelling of *raw*. Nothing may be at either: a dangling
    link is a path that exists, answered as today. A candidate that is itself a
    link is not taken, since its target would be judged away from the folder the
    caller named (a ``resolve=1`` project bound included); a screenshot is a file.
    """
    if os.path.lexists(path) or os.path.lexists(os.path.expanduser(raw)):
        return None
    candidate = space_variant_sibling(path)
    if candidate is None or os.path.islink(candidate):
        return None
    return candidate


def _space_variant_probe(path: str, raw: str) -> str | None:
    """The probe retry: the candidate's checked path when HEAD would serve it as a file.

    Stat only, as the probe is: the candidate takes the probe's validation and then
    the refusals :func:`_open_checked_file_once` makes before its open (the live
    memory store, the sensitive-path recheck, a hard-link alias of a credential),
    and must still be itself once validated (not a link).
    Any refusal, or a check that cannot finish, answers ``None``: missing, as typed.
    """
    candidate = _space_variant_candidate(path, raw)
    if candidate is None:
        return None
    try:
        found = _probe_request_path(candidate)
        if not found.path or not found.is_file or not _same_checked_path(found.path, candidate):
            return None
        if _is_live_store_file(found.path) or is_sensitive_path(found.path):
            return None
        if credential_alias_refused(os.stat(found.path), found.path):
            return None
    except (_PathProbeBusy, AliasCheckUnavailable, OSError):
        return None
    return found.path


def _open_checked_file_once(
    raw_path: str,
    *,
    tool_name: str,
    fstat_cap: int | None = None,
    log_open_failure: bool = True,
) -> _CheckedFile | _OpenDenied:
    """The open-and-check half of the file-serving security prefix, for one name.

    validate -> sensitive-path check (the floor, and the live store files
    of :func:`_is_live_store_file`) -> is-file -> ``_open_rb_nofollow``
    (through the validated directory chain where the platform can walk one) ->
    fstat (cap enforced only when *fstat_cap* is passed), then RETURNS the
    checked open file object. What happens to the bytes afterwards is
    per-endpoint POLICY and stays with the caller: the whole-read envelope
    (:func:`_open_checked`) reads and closes it, the streaming endpoint
    sniffs and serves ranges from it, the sheet endpoint hands it to the
    workbook parser. The split exists because the streaming and sheet
    endpoints must keep the open file object, so they cannot use the
    whole-read envelope -- sharing the prefix keeps ONE copy of this
    boundary for every endpoint.

    The sensitive-path gate runs through the handlers module's import-time
    ``is_sensitive_path`` alias -- ONE binding for one guard, so a test
    override (or a future hardening change) applied to
    ``files.is_sensitive_path`` is observed by every adopter instead of
    landing on whichever binding an endpoint happened to import.

    *fstat_cap* is the streaming endpoint's size policy: its fd stays open
    for range reads, so the announced size must be authoritative up front.
    Whole-read adopters pass no cap here -- an fstat pre-check races a
    concurrent writer (the file can grow between the stat and the read),
    while their bounded read caps memory unconditionally.

    *log_open_failure* keeps log volume a per-endpoint decision: a
    caller-reachable open failure (mode-000 file, EACCES on a parent) writes
    a full traceback per request when True. The whole-read envelope wants
    that traceback (its 500 is the only signal); the streaming and sheet
    endpoints answer a coded refusal instead and pass False, so a request
    loop against a known-unreadable path cannot amplify into the log.
    ``file_busy`` (another program holds the file without sharing it) logs
    one warning line, no traceback, whatever this says: it names a cause the
    operator can act on, and it ends when that program closes the file.

    Synchronous by design -- callers run it on a worker thread. Refusals are
    returned as typed codes, not responses: SEL logging and the HTTP body
    vocabulary belong to each endpoint.
    """
    import kiro_crew.dashboard.handlers as _h  # noqa: F811  # circular import

    try:
        path = _h._validate_dashboard_path(raw_path)
    except ValueError:
        # A malformed path (an embedded NUL makes realpath raise) is an
        # invalid path, not a crash.
        path = None
    if not path:
        _refuse_if_unverified(raw_path)
        return _OpenDenied("invalid_path", raw_path)
    if _is_live_store_file(path):
        return _OpenDenied("sensitive_path", path)
    if is_sensitive_path(path):
        _refuse_if_unverified(path)
        return _OpenDenied("sensitive_path", path)
    if not os.path.isfile(path):
        return _OpenDenied("not_found", path)
    # A second name of a refused file is refused BEFORE the open as well: closing any
    # descriptor of a file drops every record lock this process holds on it (see
    # _is_live_store_file), so a hard link to a database the gateway holds open
    # must not be opened and closed here.
    try:
        before: os.stat_result | None = os.stat(path)
    except OSError:
        before = None  # the open below answers it
    if before is not None:
        try:
            if credential_alias_refused(before, path):
                return _OpenDenied("sensitive_path", path)
        except AliasCheckUnavailable:
            return _OpenDenied("file_busy", path)
    # Links refused: at every component through the pinned walk on POSIX, at the
    # final name by the lstat guard on Windows -- see _open_rb_nofollow.
    try:
        fd = _open_rb_nofollow(path)
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # a link on the way or at the final name
            return _OpenDenied("symlink_refused", path)
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            # The file, or a directory on the way, went away after the is-file
            # check: nothing to read, as the pinned write answers it.
            return _OpenDenied("not_found", path)
        # A Windows sharing or lock violation (ERROR_SHARING_VIOLATION 32,
        # ERROR_LOCK_VIOLATION 33): another program holds the file without
        # sharing it for reading. It clears when that program closes the file,
        # so it is a retryable answer, not a read failure. The codes are
        # literals because this body runs on the handlers module's namespace.
        if getattr(exc, "winerror", None) in (32, 33):
            logger.warning(
                "%s could not open %s: another program has the file open", tool_name, path
            )
            return _OpenDenied("file_busy", path)
        if log_open_failure:
            # The only traceback for a failed open: adopters map the code
            # onto an outcome, and SEL records outcome, not cause.
            logger.exception("%s open failed for %s", tool_name, path)
        return _OpenDenied("read_failed", path)
    fobj = os.fdopen(fd, "rb")
    try:
        # fstat is authoritative for THIS fd; a file that grows afterwards
        # only extends past the size announced here, never past the cap.
        info = os.fstat(fobj.fileno())
    except OSError:
        with contextlib.suppress(Exception):
            fobj.close()
        if log_open_failure:
            logger.exception("%s fstat failed for %s", tool_name, path)
        return _OpenDenied("read_failed", path)
    size = info.st_size
    # A hard link gives a credential leaf an ordinary name the path check cannot see,
    # so the opened file's identity is compared with every file the name check refuses.
    # Judged again on the descriptor: a name can be added between the two, and the
    # descriptor's verdict is the one that decides what is served. shortcut: a refusal
    # here closes the descriptor, the residual of a race on the path; an open broker
    # in a separate process would close that gap.
    try:
        aliased = credential_alias_refused(info, path)
    except AliasCheckUnavailable:
        # Retryable, as a file another program holds is: the check had no time to answer.
        fobj.close()
        return _OpenDenied("file_busy", path)
    if aliased:
        fobj.close()
        return _OpenDenied("sensitive_path", path)
    if fstat_cap is not None and size > fstat_cap:
        fobj.close()
        return _OpenDenied("file_too_large", path)
    return _CheckedFile(path=path, file=fobj, size=size)


class _OpenRefusal(NamedTuple):
    """A refusal from :func:`_open_checked`: the response to return, already audited."""

    response: web.Response


class _OpenedFile(NamedTuple):
    """A successful :func:`_open_checked`: the validated path and full bytes."""

    path: str
    data: bytes


def _open_refusal(denied: _OpenDenied, *, tool_name: str) -> _OpenRefusal:
    """Audit one :func:`_open_checked_file` refusal and build its response.

    The one mapping of the open-and-check codes onto the whole-read envelope's
    SEL vocabulary and response bodies, shared by :func:`_open_checked` and by
    the streamed ``/api/file-download``, so the two cannot drift apart.
    """

    def _log(outcome: str, res: str, error: str = "") -> None:
        kw = {"error": error} if error else {}
        _sel().log_tool_invocation(
            session_key="dashboard",
            tool_name=tool_name,
            outcome=outcome,
            resources=res,
            **kw,
        )

    code, res = denied.code, denied.path
    if code == "invalid_path":
        _log("denied", res)
        if _unc_path_refused(res):
            return _OpenRefusal(
                web.json_response(
                    {"error": _UNC_PATH_REFUSED_ERROR, "code": "unc_path_refused"}, status=400
                )
            )
        return _OpenRefusal(web.json_response({"error": "invalid or forbidden path"}, status=400))
    if code == "sensitive_path":
        _log("denied", res, "sensitive_path")
        return _OpenRefusal(web.json_response({"error": "sensitive path blocked"}, status=403))
    if code == "not_found":
        _log("not_found", res)
        return _OpenRefusal(web.json_response({"error": "not found"}, status=404))
    if code == "symlink_refused":
        _log("denied", res, "symlink_rejected")
        return _OpenRefusal(web.json_response({"error": "symlinks not allowed"}, status=403))
    if code == "file_too_large":
        # Reachable only through a caller that passes fstat_cap; mapped so
        # a policy refusal can never masquerade as the 500 below.
        _log("denied", res, "file_too_large")
        return _OpenRefusal(
            web.json_response({"error": "file too large", "code": "file_too_large"}, status=413)
        )
    if code == "file_busy":
        # Retryable: the same request succeeds once the other program closes
        # the file, so it is a 503 rather than the read failure below.
        _log("failure", res, "file_busy")
        return _OpenRefusal(
            web.json_response({"error": _FILE_BUSY_ERROR, "code": "file_busy"}, status=503)
        )
    # read_failed: the residual code. (The whole-read envelope's own size
    # guard is its bounded read, because an fstat pre-check races a
    # concurrent writer while reading at most cap+1 bytes bounds memory
    # unconditionally -- the same shape as _load_sheet_payload's guard.)
    _log("failure", res)
    return _OpenRefusal(
        web.json_response({"error": "cannot read file", "code": "read_failed"}, status=500)
    )


def _open_checked(
    raw_path: str,
    *,
    tool_name: str,
    max_bytes: int,
    space_variant: bool = False,
) -> _OpenedFile | _OpenRefusal:
    """The dashboard file endpoints' shared WHOLE-READ envelope.

    The open-and-check half lives in :func:`_open_checked_file` (the prefix
    shared with the streaming and sheet endpoints); this layer is the
    whole-read policy on top: bounded read (cap enforced on the bytes
    actually read, so a concurrent writer cannot outgrow it), close, and the
    mapping of every refusal onto this envelope's SEL vocabulary and
    response bodies.

    This is a SECURITY boundary: hand-rolled copies of one mean a future
    hardening fix — a new TOCTOU guard, a tightened sniff, a cap change —
    lands in some and silently leaves the others on the old posture (the
    same shape the zip-vetting surfaces guard against).

    Per-endpoint POLICY stays with the endpoint and is passed in rather than
    copied: which cap applies, and what the endpoint does with the bytes
    afterwards (``data`` is the full file — a caller sniffing magic slices
    its own header). Only the envelope is shared.

    Returns the opened result, or a refusal carrying the response to return —
    a typed either, so a caller cannot accidentally use the data on a refusal
    path the way an ``(data, error)`` tuple invites.

    Synchronous by design — callers offload it via ``asyncio.to_thread``:
    everything here is blocking file I/O and must not run on the event loop.
    SEL audit writes are thread-safe (locked appends).
    """

    def _log(outcome: str, res: str, error: str = "") -> None:
        kw = {"error": error} if error else {}
        _sel().log_tool_invocation(
            session_key="dashboard",
            tool_name=tool_name,
            outcome=outcome,
            resources=res,
            **kw,
        )

    checked = _open_checked_file(raw_path, tool_name=tool_name, space_variant=space_variant)
    if isinstance(checked, _OpenDenied):
        return _open_refusal(checked, tool_name=tool_name)

    path = checked.path
    try:
        with checked.file as f:
            data = bounded_read(f, max_bytes + 1)
    except OSError:
        # Keep the traceback for a failed read: this 500 is the only signal,
        # and SEL records outcome, not cause.
        logger.exception("%s read failed for %s", tool_name, path)
        _log("failure", path)
        return _OpenRefusal(web.json_response({"error": "cannot read file"}, status=500))
    if len(data) > max_bytes:
        _log("denied", path, "file_too_large")
        return _OpenRefusal(web.json_response({"error": "file too large"}, status=413))

    return _OpenedFile(path=path, data=data)


def _resolve_project_relative(raw: str) -> tuple[str, str | None]:
    """Resolve a relative path against KIROCREW_PROJECT_DIR (resolve=1).

    Returns (path, None) on success -- absolute and ~-paths pass through
    unchanged -- or ("", error_code) with "cannot_resolve" (no project dir
    configured) or "outside_project" (the joined path escapes the project
    directory after realpath).
    """
    if not raw or raw.startswith(("/", "~")):
        return raw, None
    # Windows-absolute shapes (UNC \\server\share, drive C:\...) are not
    # project-relative: pass them to the validator unchanged. Joining them
    # would let os.path.realpath contact the named host (SMB round-trip)
    # before any validation runs; the validator's own network-path gate
    # sits BEFORE its realpath, so it is the safe place for these.
    if raw.startswith("\\") or ntpath.splitdrive(raw)[0]:
        return raw, None
    proj = os.environ.get("KIROCREW_PROJECT_DIR", "")
    if not proj:
        return "", "cannot_resolve"
    candidate = os.path.realpath(os.path.join(proj, raw))
    resolved_proj = os.path.realpath(proj)
    # ``path_within``, not ``resolved_proj + os.sep``: a project at a drive root
    # (``H:\``, or ``/``) keeps its trailing separator through ``realpath``, and
    # the doubled separator would put every path below it outside.
    if not sandbox_plan.path_within(candidate, resolved_proj):
        return "", "outside_project"
    return candidate, None


def _project_relative_stall_path(raw: str) -> str:
    """The path :func:`_resolve_project_relative` touches for *raw*, for the probe's stall key.

    A path it passes through unchanged is its own key, as before. A relative
    one is resolved inside the project directory, so it is charged to that
    directory: two resolves stuck on a dead project mount then refuse the next
    one. ``""`` (no key) when no project directory is set, since that answer
    touches no filesystem. Lexical, so it runs on the event loop.
    """
    if not raw or raw.startswith(("/", "~", "\\")) or ntpath.splitdrive(raw)[0]:
        return raw
    return os.environ.get("KIROCREW_PROJECT_DIR", "")


def _batch_stall_path(raws: list[str]) -> str:
    """The stall path for :func:`_classify_request_paths` over *raws*, or ``""``.

    The batch is keyed only when every path in it falls under ONE stall key;
    then that key is exactly the mount the hop can wedge on. A batch spanning
    several mounts gets no key: keying it on any one path (the first, say)
    would let two batches stuck on a dead mount listed third refuse a healthy
    mount listed first, on every route. Such a batch stays bounded by the pool.
    """
    paths = [_project_relative_stall_path(raw) for raw in raws]
    keys = {_path_probe_stall_key((p,)) for p in paths}
    return paths[0] if len(keys) == 1 else ""


def _classify_request_paths(raws: list[str]) -> list[tuple[str, str, str]]:
    """Classify each request path as ``HEAD /api/file-read?resolve=1`` would, plus the picture retry.

    Blocking; one probe-pool hop answers the whole list. Returns one
    ``(kind, audit_outcome, audited_resource)`` triple per input, in order.
    ``kind`` is ``file``, ``dir`` or ``missing``, and ``missing`` is every
    outcome the per-path route answers without a kind header: a refused
    resolution, a schema or validation refusal (a denylisted credential store
    included), a vanished path and a malformed one. Folding them in the ANSWER
    keeps the batch from being an existence oracle the single-path route is
    not; the audit outcome still tells a refusal (``denied``) from an absence
    (``not_found``), as the per-path route's audit does.
    """
    from kiro_crew.validation import FILE_READ_SCHEMA, ValidationError, validate_tool_args

    out: list[tuple[str, str, str]] = []
    for raw in raws:
        try:
            resolved, resolve_err = _resolve_project_relative(raw)
            if resolve_err is not None:
                out.append(("missing", "denied", raw))
                continue
            try:
                validate_tool_args({"path": resolved}, FILE_READ_SCHEMA)
            except ValidationError:
                out.append(("missing", "denied", resolved))
                continue
            verdict = _read_request_path(resolved, 0, space_variant=is_picture_name(resolved))
        except (OSError, ValueError):
            out.append(("missing", "denied", raw))
            continue
        except _PathProbeBusy:
            # One unverifiable path must not turn the whole batch into a retry.
            out.append(("missing", "denied", raw))
            continue
        if verdict.kind == "invalid":
            out.append(("missing", "denied", resolved))
        elif verdict.kind == "file":
            out.append(("file", "success", verdict.path))
        else:
            out.append((verdict.kind, "not_found", verdict.path))
    return out


async def api_file_kinds(request: web.Request) -> web.Response:
    """POST /api/file-kinds ``{"paths": [...]}`` -- classify many paths in one request.

    The batched form of ``HEAD /api/file-read``: the dashboard asks which of the
    path-like strings in a view name a file, a directory or nothing, so it can
    decide which to render as chips, without one request per string. Every path
    takes the per-path route's resolution (``resolve=1``, which leaves absolute
    and home-relative paths unchanged), validation and stat, and the answer is
    ``{"kinds": {<path as sent>: "file" | "dir" | "missing"}}``.

    The single-path route stays: this endpoint adds a cheaper way to ask, it
    does not change what either answer can reveal.
    """
    owner_denied = await require_owner_dashboard_request(request, "file_read")
    if owner_denied is not None:
        return owner_denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    paths = body.get("paths")
    if (
        not isinstance(paths, list)
        or len(paths) > _FILE_KINDS_MAX_PATHS
        or not all(isinstance(p, str) for p in paths)
    ):
        return web.json_response(
            {
                "error": f"paths must be a list of at most {_FILE_KINDS_MAX_PATHS} strings",
                "code": "invalid_paths",
            },
            status=400,
        )
    unique = list(dict.fromkeys(paths))
    if not unique:
        return web.json_response({"kinds": {}})
    try:
        verdicts = await _run_path_probe(
            _classify_request_paths, unique, stall_path=_batch_stall_path(unique)
        )
    except _PathProbeBusy:
        return _probe_busy_response(
            resource=f"{len(unique)} paths", tool_name="file_read", tool_kind="file_viewer"
        )
    sel = _sel()
    for _kind, outcome, resource in verdicts:
        sel.log_tool_invocation(
            session_key="dashboard",
            tool_name="file_read",
            tool_kind="file_viewer",
            outcome=outcome,
            resources=resource,
        )
    return web.json_response({"kinds": {p: v[0] for p, v in zip(unique, verdicts)}})


def _holds_text(path: str, fd: int | None, size: int, expected: str) -> bool:
    """Whether the file holds exactly *expected* as UTF-8, or a BOM plus it.

    The buffer came from a strict decode with no newline translation, and the
    browser's text decode drops a leading BOM. A size mismatch answers without
    a read, and the read stops one byte past the longest match, so a file
    that grows meanwhile is not read whole. *fd* is the open leaf descriptor
    (left at its end; afterwards it serves metadata only); ``None`` reads by
    name. Text with a lone surrogate has no UTF-8 form, so no file holds it.
    """
    try:
        want = expected.encode("utf-8")
    except UnicodeEncodeError:
        return False
    bom = b"\xef\xbb\xbf"
    if size not in (len(want), len(want) + len(bom)):
        return False
    limit = len(want) + len(bom) + 1
    if fd is None:
        with open(path, "rb") as f:
            data = f.read(limit)
    else:
        chunks = []
        while limit > 0 and (chunk := os.read(fd, min(limit, 1 << 20))):
            chunks.append(chunk)
            limit -= len(chunk)
        data = b"".join(chunks)
    return data in (want, bom + want)


def _file_write_blocking(path: str, content: str, expected: str | None = None) -> str | None:
    """Replace *path*'s contents atomically, carrying its access controls.

    Returns ``None`` on success or ``"notfound"`` when the target was rejected;
    any other failure propagates for the caller to log. A file that does not
    hold *expected* is left alone with ``"changed"`` (check, then replace).

    Split out of :func:`api_file_write` so the whole transaction runs OFF the
    event loop. Every call in here is a blocking filesystem call, and on a
    network-backed path (an SMB share, a stalled FUSE mount) each one can take
    seconds, which on the loop thread freezes chat and the heartbeat alongside
    it. Being on a worker thread also re-arms the Windows rename retry inside
    ``atomic_write``, which deliberately degrades to a single attempt when it
    finds a running loop in its own thread.

    Routing through ``open_access_control_source`` rather than a bare ``os.open``
    is what keeps this working on Windows: it returns ``None`` where the xattr
    syscalls do not exist, and a read handle held open across the write would
    make ``os.replace`` fail with ``PermissionError`` on every save there.

    ``path`` is already canonicalized by ``_validate_dashboard_path``
    (``realpath``), so its final component is symlink-free and the helper's
    ``O_NOFOLLOW`` rejects nothing legitimate -- it closes the window where that
    component is swapped for a link after the check. That refusal is a rejected
    target rather than a server fault, hence ``"notfound"`` and not an exception.
    """
    # Pin the parent chain FIRST, then address the leaf only through that
    # descriptor. The pin is what stops atomic_write's temp create and publishing
    # rename from re-resolving the parent by name, and the ORDER is what stops the
    # metadata read below from re-resolving it either: a directory replaced at
    # that name between the pin and the leaf open would otherwise supply the mode
    # and ACL while the write published into the pinned original.
    #
    # pin_parent, NOT open_dir_pinned: ``path`` is already realpath-canonicalized,
    # so every component of its parent was a real directory at validation time.
    # pin_parent walks THAT recorded chain with O_NOFOLLOW per component, so a
    # component swapped for a link since is REFUSED. open_dir_pinned would
    # realpath the chain again here and follow the swap instead -- a fresh
    # resolution cannot be more faithful than the one already done, only less.
    #
    # None on a platform that cannot walk a parent by descriptor or cannot stage
    # and rename through one, where atomic_write keeps the by-name floor. Both
    # probes are asked because they are two capabilities: atomic_write refuses a
    # descriptor it cannot use rather than silently writing by name.
    dir_fd: int | None = None
    if pinned_fs.supports_pinned_walk() and pinned_parent_replace_supported():
        try:
            dir_fd = pinned_fs.pin_parent(os.path.dirname(path), what="file directory")
        except (pinned_fs.PinnedPathRefusal, OSError):
            # Both are the same disposition -- a target that cannot be
            # reached through the tree the caller validated is rejected, not a
            # server fault -- so they share one arm rather than drifting apart.
            return "notfound"
    src_fd: int | None = None
    try:
        try:
            src_fd = open_access_control_source(path, dir_fd=dir_fd)
        except OSError:
            return "notfound"
        # os.stat by name only where nothing was pinned: with dir_fd the helper
        # always hands back a descriptor, so the mode comes from the same inode
        # the ACL does and neither is re-resolved.
        src_stat = os.fstat(src_fd) if src_fd is not None else os.stat(path)
        if expected is not None and not _holds_text(path, src_fd, src_stat.st_size, expected):
            return "changed"
        # mode= carries copymode's permission bits, and
        # preserve_access_control_from is ADDITIVE to it: bits alone drop a named
        # POSIX ACL (system.posix_acl_access) the owner set, silently, the moment
        # the replace installs a fresh inode. The
        # carry is allowlisted to the ACL and user.* names -- it must NOT replay a
        # privilege-bearing security.capability onto caller-supplied content.
        # newline="" writes the editor's text byte for byte: the read side
        # decodes the file's own endings unchanged, so the default translation
        # would turn LF into CRLF on Windows and add a CR per line to a CRLF
        # file on every save.
        atomic_write(
            path,
            content,
            newline="",
            mode=_stat_mod.S_IMODE(src_stat.st_mode),
            preserve_access_control_from=src_fd,
            parent_dir_fd=dir_fd,
            preserve_windows_dacl=True,
        )
    finally:
        for fd in (src_fd, dir_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return None
