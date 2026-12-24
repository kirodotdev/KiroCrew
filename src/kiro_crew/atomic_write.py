"""Atomic file write using unique temp filenames to avoid race conditions.

All atomic-write sites in KiroCrew should use this helper instead of
deterministic ``.tmp`` filenames, which cause ENOENT when concurrent
writers target the same file.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import hashlib
import io
import json
import logging
import os
import secrets
import stat
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeVar

from kiro_crew import macos_acl, platform_compat, windows_acl
from kiro_crew.owner_only_files import (
    OWNER_ONLY_FILE_MODE,
    is_owner_only_target,
    mkdirs_owner_only,
)

logger = logging.getLogger(__name__)

# errnos meaning "this filesystem has no extended attributes", as opposed to "the
# lookup failed". Only the former is safe to treat as "nothing to carry": a
# failed lookup is not proof that there is nothing to lose.
#
# These xattr helpers live here rather than in hooks.py because hooks.py already
# imports this leaf module transitively (via platform_compat), while this module
# must not import hooks.py (heavy, aiohttp-adjacent dependency chain). hooks.py
# re-imports them from here so the two ACL-carry sites -- safe_write_file_nolink
# and this module's atomic_write -- share one spelling of the policy.
_XATTR_UNSUPPORTED_ERRNOS = frozenset(
    e
    for e in (getattr(errno, n, None) for n in ("ENOTSUP", "EOPNOTSUPP", "ENOSYS"))
    if e is not None
)

#: Attributes an inode-replacing write reproduces on the replacement, and the
#: ONLY ones -- losing any of these leaves the new file protected less than the
#: one it replaced, which is what the carry exists to prevent.
#:
#: This is an ALLOWLIST, and that direction is the security property. Both carry
#: sites install a FRESH inode holding content the CALLER supplied, so every
#: attribute replayed onto it is applied to NEW bytes. Replaying a
#: privilege-bearing attribute therefore grants the new content whatever the old
#: file was trusted with:
#:
#: * ``security.capability`` is file capabilities. An authenticated
#:   ``/api/file-write`` or steering save that rewrites a capability-bearing file
#:   would leave e.g. ``CAP_NET_RAW`` attached to attacker-chosen content -- a
#:   privilege grant the replacement never earned.
#: * ``security.ima`` / ``security.evm`` are integrity signatures OVER THE OLD
#:   BYTES. Carrying them forges an appraisal for content that was never
#:   measured, which is worse than losing one: the file is not merely unprotected
#:   but affirmatively vouched for.
#:
#: A denylist of those three would close exactly today's cases and silently
#: re-open on the next privileged namespace the kernel grows, so the carry names
#: what it needs and drops everything else. Dropping is safe by construction: an
#: attribute the replacement never receives leaves it with the defaults a plain
#: editor save would have produced, which is the floor, not a regression.
#:
#: ``security.selinux`` is deliberately NOT here, on both halves of the argument.
#: A freshly created inode already gets its type from the parent directory's
#: transition rule -- the same label any ordinary save yields -- so carrying buys
#: nothing; and writing that attribute needs ``relabelfrom``/``relabelto`` in the
#: writing domain, which a dashboard process on an enforcing host typically lacks
#: (``EACCES``). Under the fail-closed half of :func:`_carry_xattrs` that would
#: refuse every save on exactly the hosts that are most locked down.
_CARRIED_ACCESS_CONTROL_XATTRS = frozenset(
    (
        "system.posix_acl_access",  # the file's own named-user/group ACL entries
        "system.posix_acl_default",  # the ACL children inherit (directories)
    )
)

#: Informational namespaces carried BEST EFFORT -- see :func:`_carry_xattrs`.
#: Application metadata (tags, provenance notes) is worth reproducing but never
#: worth failing a save over, and ``user.*`` is unprivileged by kernel rule: it
#: is writable by anyone who can write the file, so it can carry no authority the
#: writer did not already hold.
_CARRIED_INFORMATIONAL_XATTR_PREFIXES = ("user.",)

#: Whether this platform exposes the xattr syscalls an ACL carry needs at all.
#:
#: CPython exposes all three on Linux only. Windows has none of them, macOS has
#: ``openat`` but none of them either (its ACLs live behind ``acl_get_fd_np``,
#: which :mod:`kiro_crew.macos_acl` carries instead), and typeshed guards all
#: three behind ``sys.platform == "linux"``, so every use is a ``hasattr`` probe
#: rather than a direct call. This flag gates only what the xattr carry can READ:
#: a pinned caller still gets a descriptor from :func:`open_access_control_source`
#: regardless, because the MODE carry and the macOS ACL carry need one (see that
#: function's contract).
ACCESS_CONTROL_XATTRS_SUPPORTED = all(
    hasattr(os, name) for name in ("listxattr", "getxattr", "setxattr")
)


def pinned_parent_replace_supported() -> bool:
    """Whether an inode-replacing write can be staged and renamed through a dir fd.

    The staged temp file is created with ``os.open(name, ..., dir_fd=)`` and the
    rename that publishes it is ``renameat`` -- ``os.rename`` with both
    ``src_dir_fd`` and ``dst_dir_fd``. Both syscalls must accept a directory
    descriptor, or a caller that passes ``parent_dir_fd`` would fall through to
    the by-name floor.

    ``os.rename`` is probed rather than ``os.replace``: on this interpreter family
    ``os.rename`` is in ``os.supports_dir_fd`` while ``os.replace`` is not, and on
    POSIX ``os.rename`` already overwrites an existing destination, so the replace
    semantics hold. ``O_NOFOLLOW`` is part of the requirement because the staged
    file must refuse a link planted at the temp name.
    """
    return (
        hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
        and os.rename in os.supports_dir_fd
    )


def open_access_control_source(path: Path | str, *, dir_fd: int | None = None) -> int | None:
    """Open *path* for a :func:`atomic_write` ``preserve_access_control_from``.

    *dir_fd* is a descriptor for the destination's ALREADY-PINNED parent — the
    same one the caller hands to ``parent_dir_fd``. With it the leaf is opened as
    a bare component RELATIVE to that descriptor, so the inode whose mode and
    ACL are read is the one inside the directory the caller walked. Opening by
    name after pinning is a hole rather than a redundancy: a directory replaced
    at that name between the pin and this open makes the metadata come from the
    replacement while the write still publishes into the pinned original, so the
    original's file is handed back carrying a mode and ACL chosen by whoever did
    the replacing. Every caller that pins MUST pass it; the pinned parent is only
    worth having if nothing downstream of it is addressed by name again.

    With *dir_fd* the descriptor comes back even where the xattr syscalls are
    absent, and the Windows caveat below does not apply there: pinning needs
    ``O_DIRECTORY``, which Windows does not have, so a pinned caller is on POSIX
    and publishes with ``renameat`` rather than ``os.replace``. That case is not
    hypothetical (macOS has ``openat`` and no ``listxattr``), and both the MODE
    carry and the macOS extended-ACL carry read this descriptor, or a by-name
    ``stat`` would reintroduce exactly the mismatch above on that platform.

    Without *dir_fd*, returns ``None`` — meaning "pass no descriptor" — on a
    platform without the xattr syscalls, so an unpinned macOS caller gets no ACL
    carry. On Windows that is not merely an optimisation: there is nothing to
    carry there, AND holding a read handle open across the
    write is not free on Windows, where ``os.replace`` fails with
    ``PermissionError`` while ANY other handle is open on either path. A
    descriptor kept for a carry that cannot happen would therefore fail every
    write on that platform, which is what this helper exists to prevent — and why
    all three call sites go through it rather than spelling the ``os.open``
    themselves.

    ``O_NOFOLLOW`` carries real weight for one caller and is defense-in-depth for
    the rest. The file-write and steering updates hand in a path already
    canonicalized (``hooks.validate_file_path``) or ``lstat``-checked, so the final
    component is symlink-free by construction there and this open rejects nothing
    legitimate; it closes the window where that component is swapped for a link
    after the check. ``skills._write_skill_md`` has no such check — its guard is a
    plain ``exists()``, which FOLLOWS a link — so for that caller this open is what
    refuses a symlinked ``SKILL.md`` in the first place. An ``OSError`` propagates
    so the caller can treat it as a rejected target rather than a server fault, and
    all three do.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if dir_fd is not None:
        return os.open(os.path.basename(os.fspath(path)), flags, dir_fd=dir_fd)
    if not ACCESS_CONTROL_XATTRS_SUPPORTED:
        return None
    return os.open(path, flags)


def _should_carry_xattr(attr: str) -> bool:
    """True when *attr* is one an inode-replacing write reproduces at all.

    The gate for BOTH carry sites, applied when the source is READ so a
    privilege-bearing value is never even held in memory to be replayed by a
    later edit. See :data:`_CARRIED_ACCESS_CONTROL_XATTRS` for why this is an
    allowlist rather than a denylist of the privileged namespaces.
    """
    return attr in _CARRIED_ACCESS_CONTROL_XATTRS or attr.startswith(
        _CARRIED_INFORMATIONAL_XATTR_PREFIXES
    )


def _is_access_control_xattr(attr: str) -> bool:
    """True when losing *attr* would leave the file less protected.

    Only these justify refusing a write. `user.*` is application metadata: worth
    carrying, not worth failing a save over on a filesystem that cannot store it.
    """
    return attr in _CARRIED_ACCESS_CONTROL_XATTRS


#: What to do when the owner-only lockdown cannot be applied.
#:
#: ``"raise"`` refuses to write a secret it cannot protect. ``"warn"`` logs and
#: writes anyway. Both are deliberate, established conventions in this codebase,
#: which is why this is a parameter and not a fixed policy: ``webhooks.py`` and
#: ``dashboard/token_auth_tokens.py`` let the OSError propagate, while ``sel.py`` and
#: ``dashboard/refresh_tokens.py`` catch it and continue, because a read-only
#: filesystem must not brick SecurityEventLog init or stop refresh-token state
#: from being persisted. Losing reuse-detection state is a worse outcome there
#: than a file whose permissions could not be tightened.
RestrictErrorPolicy = Literal["raise", "warn"]

_T = TypeVar("_T")

_umask_lock = threading.Lock()
_default_mode: int | None = None

# Bounded retry budget for the Windows rename window. ``os.replace`` on Windows
# raises ``PermissionError`` when ANY other handle is open on either path, and a
# just-created temp file is exactly what a Search-indexer or AV scanner reaches
# for, so the rename can fail with WinError 5 / 32 / 33 while nothing is wrong.
# POSIX imposes no such restriction, so the retry is Windows-only: a
# PermissionError there is a genuine permission fault and must surface at once
# rather than after a second of sleeping.
#
# Shape mirrors the create-race retry in ``dashboard/token_secret.py``. A
# scanner hold is short but not instantaneous, so this trades ~0.45s of
# worst-case added latency on a doomed write against surviving the common
# transient. The numbers are a heuristic, not a measured hold-time distribution.
_REPLACE_MAX_ATTEMPTS = 10
_REPLACE_BACKOFF_SECONDS = 0.05

# Elapsed-time retry for a caller that passes ``budget_s`` to ``replace_with_retry``.
# The count-based loop above sizes for a scanner's touch (sub-half-second); a
# transcript rewrite instead loses the rename to a READER that holds the file for
# as long as it takes to parse, which the attempt count cannot cover. A caller
# that can afford to wait passes an elapsed-time budget: the sleep doubles from
# this floor to this ceiling and the loop runs until the budget is spent, then
# makes one final attempt. Only a budget-passing caller takes this arm; a caller
# that passes nothing keeps the heuristic above byte-for-byte.
_REPLACE_BUDGET_MIN_BACKOFF_SECONDS = 0.05
_REPLACE_BUDGET_MAX_BACKOFF_SECONDS = 0.40

#: The retry budget a transcript rewrite gives a reader before the rename gives
#: up. The live holder and its hold time are unmeasured; a harness held a real
#: transcript for 2.0 s and reproduced the fault, so this sits above that with
#: margin while bounding how long the session lock is held when a reader never
#: closes. The rewrite call sites pass it; the AutoNudge store passes its own
#: budget, and a caller that leaves ``budget_s`` unset keeps the count-based loop.
TRANSCRIPT_REPLACE_BUDGET_SECONDS = 3.0


def _get_default_mode() -> int:
    """Return umask-based default file mode, cached after first call (thread-safe)."""
    global _default_mode
    if _default_mode is None:
        with _umask_lock:
            if _default_mode is None:
                u = os.umask(0)
                os.umask(u)
                _default_mode = 0o666 & ~u
    return _default_mode


def _encode(content: str | bytes, *, newline: str | None) -> bytes:
    """Return the exact bytes the replaced ``open()`` would have put on disk.

    Encoding goes through :class:`io.TextIOWrapper` rather than
    ``str.encode("utf-8")`` so the ``newline=`` contract stays byte-for-byte
    identical: ``None`` means translate ``\\n`` to ``os.linesep``, so a plain
    encode would silently stop emitting CRLF on Windows for every caller that
    does not pass ``newline`` explicitly. Delegating keeps that translation
    table in the stdlib instead of reimplementing it here.
    """
    if isinstance(content, bytes):
        return content
    buffer = io.BytesIO()
    encoder = io.TextIOWrapper(buffer, encoding="utf-8", newline=newline, write_through=True)
    encoder.write(content)
    encoder.flush()
    encoder.detach()  # unhook the wrapper only; the BytesIO stays open
    return buffer.getvalue()


def text_bytes(content: str) -> bytes:
    """The exact bytes :func:`atomic_write` puts on disk for text *content* on this platform.

    For a writer that must also keep a copy of what it published (the keystone endorsed
    copies, ``config.loosening_provenance``): encode once with this and hand
    :func:`atomic_write` the same ``bytes``, so the copy equals the file on Windows too,
    where text mode writes ``\\r\\n``.
    """
    return _encode(content, newline=None)


def _write_all(fd: int, data: bytes, path: Path) -> None:
    """Write every byte of *data* to *fd*, or raise.

    ``write(2)`` may transfer fewer bytes than requested and report the count
    with no error, so one unchecked call can publish a truncated file. Looping
    alone is not sufficient either: :class:`io.BufferedWriter` loops, but it
    retries a raw write reporting 0 bytes *forever*, so a raw layer making no
    progress hangs the caller instead of failing it (measured: a buffered write
    over such a raw never returns). Treat a persistent 0 as the error it is.
    This is the shape ``sel.py`` already used by hand for the SEL HMAC key, for
    exactly this reason.
    """
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written == 0:
            raise OSError(
                f"short write persisting {path}: os.write reported 0 bytes with "
                f"{len(view)} of {len(data)} still pending"
            )
        view = view[written:]


def append_line(
    path: Path | str,
    line: str,
    *,
    fsync: bool = False,
    opener: Callable[[str, int], int] | None = None,
    check_tail: bool = True,
) -> None:
    """Append *line* and a line ending to *path*, or leave the file as it was.

    A full disk keeps the bytes a failed ``write`` already accepted, so a bare
    ``open(path, "a")`` leaves the start of the line with no newline, and the next
    append lands on that same line: a line-per-record reader cannot parse it and
    drops both records. This helper prevents that in two ways:

    - On any failure it truncates the file back to its size before the write and
      re-raises, so the caller still sees the error and the file holds whole lines.
    - When the file does not end in a newline (a tail torn by a kill, where no
      handler ran), it starts the new record on a fresh line.

    The bytes are the ones ``open(path, "a")`` writes: UTF-8, with ``\\n``
    translated to ``os.linesep``. The caller must serialize appends to *path*
    (each caller holds a per-file lock), because the truncate would otherwise
    cut a row a concurrent writer appended. *opener* replaces ``os.open`` the
    way ``open(..., opener=)`` does; without it a new file gets ``0o666``
    masked by the umask, as the builtin gives it. ``check_tail=False`` skips
    the one-byte tail read, for a caller that knows the file ends in a newline
    because it wrote that end itself and the file is unchanged since.
    """
    target = Path(path)
    data = _encode(line + "\n", newline=None)
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | os.O_APPEND
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)  # 0 where os.O_NOFOLLOW does not exist
    )
    if opener is not None:
        fd = opener(os.fspath(target), flags)
    else:
        fd = os.open(target, flags, 0o666)
    try:
        size = os.fstat(fd).st_size
        if size and check_tail:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":
                data = _encode("\n", newline=None) + data
        try:
            _write_all(fd, data, target)
            if fsync:
                os.fsync(fd)
        except BaseException:
            try:
                os.ftruncate(fd, size)
            except OSError:
                logger.warning(
                    "append_line: could not take back a failed append to %s", target, exc_info=True
                )
            raise
    finally:
        os.close(fd)


#: Bytes of randomness in a pinned-parent temp name. tempfile.mkstemp uses eight
#: random characters; matching that entropy keeps the collision odds equivalent to
#: the by-name floor while the O_EXCL create below is what actually makes the name
#: unique -- a collision simply retries.
_PINNED_TMP_RANDOM_BYTES = 6
_PINNED_TMP_MAX_ATTEMPTS = 100


def _mkstemp_at(dir_fd: int) -> tuple[int, str]:
    """Create a unique temp file relative to *dir_fd*; return ``(fd, name)``.

    ``tempfile.mkstemp`` cannot be driven through a directory descriptor -- it
    only takes a ``dir=`` PATH, which re-resolves every component and so reopens
    exactly the ancestor-swap window the pinned parent exists to close. This is
    the descriptor-relative equivalent: ``O_CREAT|O_EXCL|O_NOFOLLOW`` under the
    pinned parent, so the create is atomic, refuses a link planted at the temp
    name, and never leaves the directory the caller walked.

    The name is returned as a bare component (no directory part); the caller
    addresses it only through *dir_fd*, never by joining it to a path.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_BINARY", 0)
    for _ in range(_PINNED_TMP_MAX_ATTEMPTS):
        token = base64.urlsafe_b64encode(os.urandom(_PINNED_TMP_RANDOM_BYTES)).decode("ascii")
        token = token.rstrip("=").replace("-", "_")
        name = f".{token}.tmp"
        try:
            fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
        except FileExistsError:
            continue
        return fd, name
    raise OSError(  # pragma: no cover - 100 consecutive collisions is not reachable
        errno.EEXIST, "could not create a unique temp file under the pinned parent"
    )


#: ``tempfile.mkstemp``'s name alphabet. The by-name temp below keeps mkstemp's
#: ``tmp`` + eight of these + ``.tmp`` shape, because the crash-residue sweepers
#: match exactly that (``session_staging_sweep._DEFAULT_PREFIX_TEMP_RE``,
#: ``agents_janitor._TEMP_PATTERNS``).
_MKSTEMP_NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_"


def _mkstemp_by_name(directory: str) -> tuple[int, str]:
    """``tempfile.mkstemp(dir=directory, suffix=".tmp")`` with a bounded retry.

    Windows only. CPython 3.12's mkstemp retries a ``PermissionError`` there
    whenever ``os.access(dir, os.W_OK)`` is true, up to ``os.TMP_MAX`` (2**31 - 1)
    times. ``os.access`` on Windows checks only the read-only attribute, so a
    process the DACL or the integrity label refuses (a Low-integrity sandboxed
    child writing ``%USERPROFILE%``) spins at full CPU instead of raising.
    This loop retries only a name collision, like :func:`_mkstemp_at`, so a
    refused create raises at once. The access mode and ``O_BINARY`` match mkstemp.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    directory = os.path.abspath(directory)
    for _ in range(_PINNED_TMP_MAX_ATTEMPTS):
        token = "".join(secrets.choice(_MKSTEMP_NAME_CHARS) for _ in range(8))
        name = os.path.join(directory, f"tmp{token}.tmp")
        try:
            fd = os.open(name, flags, 0o600)
        except FileExistsError:
            continue
        return fd, name
    raise FileExistsError(errno.EEXIST, "could not create a unique temp file", directory)


def on_event_loop() -> bool:
    """Whether this thread is currently running an asyncio event loop.

    Mirrors the probe guarding ``CronService``'s store lock: a worker started by
    ``asyncio.to_thread`` or ``run_in_executor`` has no running loop of its own,
    so a caller that offloads its write keeps the retry while the loop thread
    itself never sleeps.

    Public because it decides more than this module's own retries.
    ``config/loader_document.py``'s ``write_config_atomically`` asks it before applying the
    Windows owner-only DACL, whose cost on a network-homed data home is bounded
    only by SMB. Both uses turn on the same property: the answer is about the
    CALLING THREAD, so it holds no matter how many synchronous helpers sit between
    a coroutine and the call, and a caller earns the stronger behavior by
    offloading rather than by declaring anything.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def replace_with_retry(src: Path | str, dst: Path | str, *, budget_s: float | None = None) -> None:
    """``os.replace(src, dst)``, retrying the Windows sharing-violation window.

    Atomic replacement is the last step of every tmp-file-plus-rename writer. On
    Windows that rename fails with ``PermissionError`` if any other handle is
    open on either path. An indexer or an AV scanner touching the freshly
    written temp file is enough, so a correct atomic write can still lose its
    payload for reasons unrelated to the caller. Retry a bounded number of times
    so the transient resolves instead of propagating.

    On POSIX this is a plain ``os.replace``: the OS permits replacing an open
    file, so a ``PermissionError`` means the caller genuinely cannot write there
    and is re-raised immediately rather than slept over.

    The retry sleeps, so it is gated on there being no running event loop in
    this thread. A caller reached from the gateway loop gets the plain
    ``os.replace`` semantics it had before this retry existed: the
    ``PermissionError`` propagates on the first attempt rather than pausing the
    single loop for the whole budget (``no-blocking-call-on-event-loop``). This
    is a property of this function, so it holds no matter how many sync helpers
    sit between a coroutine and this call. Callers wanting the retry on a
    loop-driven path offload the write (``asyncio.to_thread`` /
    ``run_in_executor``), as ``AutoNudgeService`` already does; the worker has no
    loop of its own, so the retry applies there.

    The final attempt sits OUTSIDE the retry loop on purpose. With it inside,
    a budget of 0 would skip the body entirely and return having renamed
    nothing, which every caller reads as success: a silently lost write. Out
    here, any budget of 1 or less simply degrades to a plain ``os.replace``.

    *budget_s* changes what "bounded" means WITHOUT changing anything else. Left
    unset (the default, every caller but the transcript rewrites and the
    AutoNudge store), the loop is the count-based heuristic above:
    ``_REPLACE_MAX_ATTEMPTS - 1`` sleeps of
    ``_REPLACE_BACKOFF_SECONDS`` each, then the final attempt. Set, the sleep
    doubles from ``_REPLACE_BUDGET_MIN_BACKOFF_SECONDS`` up to
    ``_REPLACE_BUDGET_MAX_BACKOFF_SECONDS`` and the loop runs until
    ``time.monotonic`` shows *budget_s* elapsed, then makes the final attempt.
    This arm exists because a transcript rewrite loses the rename to a READER
    that holds the file for as long as it parses, not to a scanner's momentary
    touch, so an elapsed-time bound covers it where an attempt count cannot. On
    exhaustion the budget arm logs one WARNING with the path, the destination's
    size, the attempts made and the elapsed time (the count arm stays silent,
    as before, since its callers' comments already own that trade-off). The
    POSIX and on-loop re-raises are unchanged: both arms re-raise at once
    there, so neither waits for a budget on a path where a ``PermissionError``
    is genuine or the single loop must not sleep.
    """
    if budget_s is not None:
        _replace_with_budget(src, dst, budget_s)
        return
    _retry_sharing_window(os.replace, src, dst, clear_read_only=True)


def replace_with_retry_checked(
    src: Path | str, dst: Path | str, before_each: Callable[[], None]
) -> None:
    """:func:`replace_with_retry`'s count arm, running *before_each* before EVERY attempt.

    For a writer that checks the destination is still the file it read (a
    compare-and-swap, a transcript repair) right before it renames. A check made
    once, before the retry, goes stale during the backoff: a scanner holding the
    temp fails the rename while the destination stays writable, so a save can
    land in between and the next attempt would overwrite it. Anything
    *before_each* raises ends the call with no rename; a ``PermissionError`` from
    it is retried like the rename's own.
    """

    def _checked_replace(source: str, target: str) -> None:
        before_each()
        os.replace(source, target)

    _retry_sharing_window(_checked_replace, src, dst, clear_read_only=True)


def rename_with_retry(src: Path | str, dst: Path | str, *, budget_s: float | None = None) -> None:
    """``os.rename(src, dst)``, retrying the same window as :func:`replace_with_retry`.

    For a move that must never overwrite: on Windows ``os.rename`` refuses an
    existing *dst* with ``FileExistsError``, which is not retried. The retry
    budget, the Windows-only gate, the no-sleep-on-the-event-loop rule and the
    final attempt outside the loop are the count arm's, shared through one loop.
    A *budget_s* uses the elapsed-time arm instead, as ``replace_with_retry`` does.
    """
    if budget_s is not None:
        _replace_with_budget(src, dst, budget_s, rename=os.rename)
        return
    _retry_sharing_window(os.rename, src, dst)


def _clear_read_only_destination(dst: Path | str) -> bool:
    """Clear the Windows read-only attribute on the file at *dst*; True if it was set.

    Windows refuses to replace a file that carries the read-only attribute
    (``WinError 5``), and no retry clears it, so the rename would sleep through its
    whole budget and fail. POSIX replaces such a file, since the rename needs
    write access to the folder only, so clearing it here gives a replace the same
    result on both. On Windows ``st_mode`` lacks ``S_IWRITE`` exactly when the
    attribute is set, and ``os.chmod`` only toggles that attribute, so the file's
    ACL is untouched and a refusal the ACL makes still fails the next attempt.
    A link or other name surrogate is left alone, as ``rmtree_force`` leaves it.
    """
    try:
        info = os.lstat(dst)
        if (
            stat.S_ISREG(info.st_mode)
            and not info.st_mode & stat.S_IWRITE
            and not platform_compat.lstat_is_name_surrogate(info)
        ):
            os.chmod(dst, stat.S_IMODE(info.st_mode) | stat.S_IWRITE)
            # The path stays out: a caller's path can name a secret (a token file).
            logger.info("cleared the read-only attribute on a destination to replace it")
            return True
    except OSError:
        pass
    return False


def _retry_sharing_window(
    rename: Callable[[str, str], None],
    src: Path | str,
    dst: Path | str,
    *,
    clear_read_only: bool = False,
) -> None:
    """The count arm of :func:`replace_with_retry`, for any by-name rename.

    *clear_read_only* is for a rename that replaces: a refused attempt over a
    read-only destination clears the attribute and tries again at once (see
    :func:`_clear_read_only_destination`). A no-overwrite rename leaves it unset.
    """
    for attempt in range(_REPLACE_MAX_ATTEMPTS - 1):
        try:
            rename(str(src), str(dst))
            return
        except PermissionError:
            if not platform_compat.IS_WINDOWS:
                raise
            if clear_read_only and _clear_read_only_destination(dst):
                continue
            if on_event_loop():
                logger.debug(
                    "atomic rename contended at %s on the event loop; "
                    "re-raising instead of sleeping (offload the write to retry)",
                    dst,
                )
                raise
            logger.debug(
                "atomic rename contended at %s; retrying (attempt %d/%d)",
                dst,
                attempt + 1,
                _REPLACE_MAX_ATTEMPTS,
            )
            time.sleep(_REPLACE_BACKOFF_SECONDS)
    rename(str(src), str(dst))


def _replace_with_budget(
    src: Path | str,
    dst: Path | str,
    budget_s: float,
    *,
    rename: Callable[[str, str], None] | None = None,
) -> None:
    """The elapsed-time arm of :func:`replace_with_retry` (and of a budgeted
    :func:`rename_with_retry`, which passes ``os.rename`` as *rename*).

    Retries ``os.replace`` while a reader holds the destination, doubling the
    sleep from ``_REPLACE_BUDGET_MIN_BACKOFF_SECONDS`` to
    ``_REPLACE_BUDGET_MAX_BACKOFF_SECONDS`` until *budget_s* has elapsed, then
    makes one final un-slept attempt so a budget of 0 or less degrades to a
    plain ``os.replace`` rather than renaming nothing. POSIX and the event loop
    re-raise on the first fault exactly as the count arm does.
    """
    move = rename if rename is not None else os.replace
    started = time.monotonic()
    backoff = _REPLACE_BUDGET_MIN_BACKOFF_SECONDS
    attempts = 0
    cleared = False
    while True:
        try:
            move(str(src), str(dst))
            return
        except PermissionError:
            attempts += 1
            if not platform_compat.IS_WINDOWS:
                raise
            # Once: a cleared attribute that comes back is left to the budget.
            if not cleared and _clear_read_only_destination(dst):
                cleared = True
                continue
            if on_event_loop():
                logger.debug(
                    "atomic rename contended at %s on the event loop; "
                    "re-raising instead of sleeping (offload the write to retry)",
                    dst,
                )
                raise
            elapsed = time.monotonic() - started
            if elapsed >= budget_s:
                break
            logger.debug(
                "atomic rename contended at %s; retrying within budget "
                "(attempt %d, %.2fs/%.2fs elapsed)",
                dst,
                attempts,
                elapsed,
                budget_s,
            )
            # Never sleep past the budget: trim the last backoff so the loop
            # stops at the bound rather than one whole ceiling-sleep beyond it.
            time.sleep(min(backoff, max(0.0, budget_s - elapsed)))
            backoff = min(backoff * 2, _REPLACE_BUDGET_MAX_BACKOFF_SECONDS)
    try:
        move(str(src), str(dst))
    except PermissionError:
        # The size records how big the file was when a reader outlasted the
        # budget, so later sightings show whether long holds follow its size.
        try:
            size = f"{os.stat(dst).st_size} bytes"
        except OSError:
            size = "size unknown"
        logger.warning(
            "atomic rename at %s (%s) still contended after %.2fs and %d attempts; giving up",
            dst,
            size,
            time.monotonic() - started,
            attempts + 1,
        )
        raise


#: ``fsync`` on a directory that the platform or filesystem simply cannot express.
#: Every other errno is a real failure and is raised, because a caller whose next
#: step destroys the only other copy must not read "could not sync" as "synced".
_DIR_SYNC_UNSUPPORTED = frozenset(
    code
    for code in (
        getattr(errno, name, None)
        for name in ("EINVAL", "ENOTSUP", "EOPNOTSUPP", "EPERM", "EACCES", "EBADF", "ENOSYS")
    )
    if code is not None
)


def _close_quietly(fd: int, path: Path | str) -> None:
    """Close a directory descriptor, logging rather than raising.

    POSIX releases the descriptor even when ``close`` reports an error, so there is no
    leak to recover from — only a diagnostic, and one that is never the most useful
    thing the caller could be told.
    """
    try:
        os.close(fd)
    except OSError:
        logger.warning("could not close the directory descriptor for %s", path, exc_info=True)


def fsync_open_dir(dir_fd: int, path: Path | str, *, best_effort: bool = False) -> None:
    """``fsync`` an ALREADY-OPEN directory descriptor the caller owns and will close.

    The same durability guarantee as :func:`fsync_dir`, for a caller that already holds
    the directory open — a pinned descendant descriptor, say — rather than a path to
    open. The two differ only in who owns the descriptor: :func:`fsync_dir` opens and
    closes its own, so it can report a deferred write error surfaced by ``close``; this
    one must not close a descriptor it did not open, so the caller's ``finally`` closes
    it and the deferred-close check does not apply here.

    The unsupported-errno handling is identical and deliberately so. A bare
    ``os.fsync`` on a directory descriptor raises on exactly the environments
    :func:`fsync_dir` already tolerates — Windows has no directory descriptor to open
    at all, and some filesystems (network mounts in particular) reject a directory
    ``fsync`` with ``EINVAL``/``ENOTSUP``. There the atomic rename plus the file
    ``fsync`` are the guarantee available, and raising would turn a completed write
    into a reported failure. A genuine I/O failure such as ``EIO`` is NOT in that set,
    so it still propagates: it means the device did not take the write, and a caller
    whose next step destroys the only other copy must not read that as "synced".

    ``best_effort=True`` downgrades even a genuine failure to a warning, for a caller
    whose operation is already committed where the sync only firms up a step that has
    happened; see :func:`fsync_dir` for why.
    """
    try:
        os.fsync(dir_fd)
    except OSError as exc:
        if exc.errno in _DIR_SYNC_UNSUPPORTED:
            logger.debug(
                "this filesystem does not support syncing the directory %s (%s)",
                path,
                errno.errorcode.get(exc.errno or 0, exc.errno),
            )
            return
        if best_effort:
            logger.warning(
                "could not sync the directory %s; its entries may not be durable",
                path,
                exc_info=True,
            )
            return
        raise


def fsync_dir(path: Path | str, *, best_effort: bool = False) -> None:
    """Force a directory's own entries out, so a create or rename survives a crash.

    The half that :func:`atomic_write`'s ``fsync=True`` does not cover. Syncing the
    file descriptor forces the DATA; the name that reaches it lives in the parent
    directory, and until that directory is synced a power-off can return from
    ``os.replace`` and still come back to the old entry, with the new file's name
    recorded nowhere. Any writer whose next step destroys the only other copy —
    unlinking the source of a move, emptying a staging area — has to sync the
    directory too, or its "the replacement is safely in place" is not yet true.

    Deliberately NOT a ``sync_dir=`` option on :func:`atomic_write`: that would
    change the durability cost of every existing caller. This is opt-in, so the
    callers that need the guarantee pay for it and the rest are untouched.

    **Quiet where a directory sync cannot be expressed, and only there.** Windows has
    no directory descriptor to open, and some filesystems (network mounts in
    particular) reject ``fsync`` on a directory; there the atomic rename plus the
    file ``fsync`` are the guarantee available, and raising would turn a completed
    write into a reported failure. But an ``EIO`` is not that case — it says the
    device did not take the write — so it is raised. Swallowing it would hand the
    caller a false "durable" just before it unlinks the only other copy, which is the
    data loss this helper exists to prevent.

    ``best_effort=True`` downgrades even that to a warning, and exists for one shape
    of caller: one whose operation is ALREADY COMMITTED, where the sync only firms up
    a step that has happened. Raising at such a point does not protect anything — it
    reports completed work as failed, and a caller that then treats the work as
    un-done is the worse outcome. It is a keyword rather than a bare
    ``except OSError`` at the call site so the decision is visible, single-pathed, and
    still logged.
    """
    try:
        dir_fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        if platform_compat.IS_WINDOWS:
            # The platform case: no directory descriptors at all.
            return
        if best_effort:
            logger.warning("could not open %s to sync it; its entries may not be durable", path)
            return
        raise
    try:
        fsync_open_dir(dir_fd, path, best_effort=best_effort)
    except OSError:
        # The fsync error is the informative one, so the close is quiet here: raising a
        # close error on top would mask the reason.
        _close_quietly(dir_fd, path)
        raise
    # The sync reported success — but ``close`` can report a write error the kernel
    # deferred, which for a caller whose next step is to unlink the only other copy
    # is the same signal as a failed fsync. So it is checked, and it honours
    # best_effort for the same reason the fsync above does: a caller past its point of
    # no return cannot act on it. Not in a ``finally``: that would let a close error
    # replace an in-flight fsync error with a less informative one.
    try:
        os.close(dir_fd)
    except OSError:
        if not best_effort:
            raise
        logger.warning(
            "could not close the descriptor for %s; its entries may not be durable",
            path,
            exc_info=True,
        )


def read_bytes_with_retry(path: Path | str, *, max_bytes: int | None = None) -> bytes:
    """``Path.read_bytes()``, retrying the Windows sharing-violation window.

    The read-side twin of :func:`replace_with_retry`, and the same OS fact seen
    from the other end: on Windows a read fails with ``PermissionError``
    (``WinError 32``) while another handle holds the file open for write, so a
    reader can lose to a concurrent tmp-file-plus-rename writer that is
    perfectly correct. POSIX permits the read, which is why this class of bug
    only ever surfaces on the ``Backend Tests (Windows)`` matrix and on Windows
    hosts.

    Only ``PermissionError`` is retried. ``FileNotFoundError`` and a decode or
    parse failure propagate untouched: they mean the file is absent or damaged,
    and sleeping cannot change either.

    Shares :data:`_REPLACE_MAX_ATTEMPTS` / :data:`_REPLACE_BACKOFF_SECONDS` with
    the rename retry deliberately. Both bound the same transient — one Windows
    sharing-violation window — so a second knob would only let the two halves of
    one behaviour drift apart.

    On POSIX a ``PermissionError`` is a genuine access fault and is re-raised
    immediately rather than slept over, and the retry is gated on there being no
    running event loop in this thread: a caller reached from the gateway loop
    gets the plain single-attempt semantics instead of pausing the one loop for
    the whole budget. Callers wanting the retry from a loop-driven path offload
    the read (``asyncio.to_thread`` / ``run_in_executor``), which is what
    ``CrewStore``'s builder already does.

    The final attempt sits OUTSIDE the loop for the same reason it does in
    :func:`replace_with_retry`: with it inside, a budget of 0 would fall out
    having read nothing and return ``None`` to a caller expecting bytes.

    ``max_bytes`` bounds the allocation, not the file: at most that many bytes
    are read and returned, so a caller enforcing a size cap passes ``cap + 1``
    and refuses the document when the result is longer than ``cap`` -- without
    first allocating whatever an oversized file at the path happens to hold.
    ``None`` (the default) reads the whole file.
    """
    target = Path(path)
    return retry_read_sharing_window(lambda: _read_bytes(target, max_bytes), target)


def retry_read_sharing_window(read: Callable[[], _T], target: Path | str) -> _T:
    """Call *read*, retrying the Windows sharing-violation window it can lose to.

    The loop behind :func:`read_bytes_with_retry`, for a reader that must open
    the file its own way (a descriptor-pinned, no-reparse open, say) and so
    cannot hand over a bare path. *read* is called again only on
    ``PermissionError``, only on Windows, and only off the event loop, with the
    same budget and the same final attempt outside the loop. *target* names the
    file in the debug lines.
    """
    for attempt in range(_REPLACE_MAX_ATTEMPTS - 1):
        try:
            return read()
        except PermissionError:
            if not platform_compat.IS_WINDOWS:
                raise
            if on_event_loop():
                logger.debug(
                    "read contended at %s on the event loop; re-raising instead "
                    "of sleeping (offload the read to retry)",
                    target,
                )
                raise
            logger.debug(
                "read contended at %s; retrying (attempt %d/%d)",
                target,
                attempt + 1,
                _REPLACE_MAX_ATTEMPTS,
            )
            time.sleep(_REPLACE_BACKOFF_SECONDS)
    return read()


def _read_bytes(target: Path, max_bytes: int | None) -> bytes:
    """One read attempt: whole file, or the first ``max_bytes`` bytes of it."""
    if max_bytes is None:
        return target.read_bytes()
    with target.open("rb") as handle:
        return handle.read(max_bytes)


#: Emit the read-degrade warning at most once per (logger, path) in a process.
#: A read that keeps losing to a concurrent writer would otherwise repeat the
#: line every poll cycle; one line names the degrade.
#:
#: Two properties the dedup store must hold, because the key is caller-derived:
#: it keeps a FIXED-SIZE digest of (logger name, path), never the path string
#: itself, and it is BOUNDED -- a flood of distinct contended paths evicts the
#: oldest digests rather than growing the set without limit. A full path kept
#: forever is unbounded caller-controlled RSS; a 16-byte digest under a hard cap
#: is neither.
_READ_DEGRADE_SEEN_CAP = 4096
_READ_DEGRADE_SEEN: "OrderedDict[bytes, None]" = OrderedDict()
_READ_DEGRADE_SEEN_LOCK = threading.Lock()


def read_json_or(
    path: Path | str,
    default: Any,
    *,
    logger: logging.Logger,
    what: str | None = None,
) -> Any:
    """``json.loads`` a small file, returning ``default`` and SIGNALLING a degrade.

    The read-side companion to the many hand-written
    ``try: json.loads(path.read_text()) except (OSError, ...): return <fallback>``
    guards in the tree. Those fold three distinct outcomes into one silent
    fallback, so a genuinely absent file and a momentary read failure look
    identical in ``kirocrew logs``. This helper keeps the tolerance and adds one
    signal for the case that was mute:

    * **Absent** (``FileNotFoundError``) -- return ``default`` silently. The
      ordinary "no file yet" case; nothing has degraded.
    * **Malformed / undecodable** (``json.JSONDecodeError``, a decode error, or
      any other ``ValueError``) -- return ``default`` silently. Preserves the
      deliberate decode-tolerance the callers already have: a damaged or
      wrong-encoding file must not crash the reader, and sleeping cannot mend it.
    * **A non-absent ``OSError`` / ``PermissionError``** -- emit exactly one
      ``logger.warning`` and return ``default``. On Windows a read of a whole,
      correct file raises ``PermissionError`` (``WinError 32``) while another
      handle holds it open for a tmp-file-plus-``os.replace`` write, the read
      twin of the window :func:`replace_with_retry` survives. POSIX permits the
      read, so this leg fires only on a real fault there. This is the outcome the
      hand-written guards were silent about.

    The bytes are read through :func:`read_bytes_with_retry`, so the Windows
    sharing-violation window is retried first (off the event loop) and only a
    degrade that OUTLASTS the retry budget reaches the warning -- retry and
    signal compose, they do not duplicate.

    The warning carries only an exception-class name, a fixed outcome word, and
    the caller's optional *what* label. It NEVER carries the path, the file
    bytes, a slug, a URL, a secret, or any subject key -- a log line about a
    degraded read must not become a channel for the content that failed to read.

    *logger* is the caller's own module logger, so the line is attributed to the
    site that degraded. *what* is a short, non-sensitive noun for the document
    ("dev_fleet config", "issue signals") when the module logger name alone is
    not enough to place it. The warning is bounded to one line per (logger, path)
    per process.
    """
    target = Path(path)
    try:
        raw = read_bytes_with_retry(target)
    except FileNotFoundError:
        # Genuinely absent -- the ordinary "no file yet" case. Silent, as before.
        return default
    except OSError as exc:
        # A file that EXISTS but could not be read: the Windows sharing-violation
        # window that outlasted the retry, or a real access fault. This is the
        # leg the hand-written guards folded into the absent case with no signal.
        _warn_read_degrade(logger, target, exc, what)
        return default
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        # Malformed JSON or undecodable bytes -- damaged or wrong-encoding file.
        # Silent and tolerant exactly as before; a retry cannot repair content.
        # ``json.JSONDecodeError`` is a ``ValueError``, so both are caught here.
        return default


def _warn_read_degrade(
    logger: logging.Logger,
    path: Path,
    exc: OSError,
    what: str | None,
) -> None:
    """Emit the single read-degrade WARNING, deduped by (logger, path).

    The dedup store never holds the path. The key is a 16-byte BLAKE2b digest of
    ``(logger name, path)``, so a caller-controlled path contributes a
    fixed-size value, and the store is a bounded LRU: once it reaches
    ``_READ_DEGRADE_SEEN_CAP`` the oldest digest is evicted. A flood of distinct
    contended paths therefore costs a bounded amount of memory and can at worst
    re-warn a long-idle path once more, never grow without limit.
    """
    digest = hashlib.blake2b(
        f"{logger.name}\x00{path}".encode("utf-8", "surrogatepass"), digest_size=16
    ).digest()
    with _READ_DEGRADE_SEEN_LOCK:
        if digest in _READ_DEGRADE_SEEN:
            _READ_DEGRADE_SEEN.move_to_end(digest)
            return
        _READ_DEGRADE_SEEN[digest] = None
        if len(_READ_DEGRADE_SEEN) > _READ_DEGRADE_SEEN_CAP:
            _READ_DEGRADE_SEEN.popitem(last=False)
    suffix = f" what={what}" if what else ""
    logger.warning(
        "read degraded; returning default (error_type=%s outcome=default_returned%s)",
        type(exc).__name__,
        suffix,
    )


def _resolved_or_none(path: Path) -> Path | None:
    """``path.resolve()``, or ``None`` when the platform cannot resolve it.

    A symlink loop or a vanished component ends here. Both exception types are
    caught on purpose: ``Path.resolve()`` raises ``OSError`` for most failures,
    but on Python 3.10 a symlink LOOP raises ``RuntimeError`` instead (pathlib
    only moved that path onto ``os.path.realpath`` in 3.11), and this repo still
    supports 3.10. Letting that escape would crash the caller -- a Discord
    resume write, a token store -- where the whole point of this helper is to
    turn "cannot prove where the write lands" into a refusal.

    Callers treat ``None`` as "cannot prove", which is a refusal on the write
    path rather than a pass.
    """
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def _owned_roots() -> tuple[Path, ...]:
    """The directory roots Kiro Crew itself creates and owns.

    Resolution goes through ``config.paths`` lazily: importing it at module scope
    would tie this leaf helper to the config package, and calling it at import
    time would resolve the data home as a side effect of importing a writer.
    Every entry is best-effort -- a host where one cannot be resolved simply
    contributes no anchor rather than failing the write. ``kiro_home()`` resolves
    its override, so it can raise the same ``RuntimeError`` a looped link gives
    :func:`_resolved_or_none`.

    ``data_home()`` performs start-of-process maintenance (a ``mkdir``, and a
    recovery-breadcrumb refresh) on the FIRST resolution in a process, so a
    secret write before ``ensure_data_home()`` can trigger it from here. The
    ``mkdir`` is subsumed by this write's own ``path.parent.mkdir`` a few lines
    later; the breadcrumb is a stat plus one small write, once per process.
    """
    from kiro_crew.config import paths as config_paths

    roots: list[Path] = []
    for resolver in (config_paths.data_home, config_paths.legacy_home, config_paths.kiro_home):
        try:
            roots.append(Path(resolver()))
        except (OSError, RuntimeError, ValueError):  # pragma: no cover - defensive
            continue
    return tuple(roots)


def _link_trust_anchor(parent: Path) -> tuple[Path, tuple[str, ...]] | None:
    """Split *parent* into (anchor, the names below it), or ``None``.

    The anchor is where "a link here is not ours" starts being true. At or ABOVE
    it a link is the operator's own deployment choice and must keep working: a
    symlinked ``$HOME`` (``/home/u -> /local/home/u``) or a data home relocated
    onto another disk are both supported, and ``config/loader_document.py`` documents a
    symlinked ``config.json`` as a normal setup. BELOW the anchor every
    directory is created by Kiro Crew's own ``mkdir`` calls, so a link there was
    planted by something else.

    The anchor comes back in *parent*'s own LEXICAL namespace together with the
    names below it, so ``anchor.joinpath(*names) == parent``. An anchor handed
    back in the resolved namespace instead would let a link BELOW it satisfy an
    anchor comparison merely by pointing at the anchor, which is the shape that
    slipped through the first version of this guard.

    The SHALLOWEST matching depth wins, so a component that maps onto an owned
    root while a real owned root sits above it in the same chain cannot claim to
    be the anchor and hide itself from the walk.

    Containment is tried lexically FIRST and only then against the resolved
    parent. Order matters: for a path lexically inside an owned tree the lexical
    reading is the truthful one, while its resolved form may have been bent
    elsewhere by exactly the link this guard looks for. The resolved attempt
    exists for the other case, a caller naming the tree through an outside alias
    such as a data home reached by its symlink.
    """
    roots = _owned_roots()
    if not roots:
        logger.debug("link anchor not found: roots=0")
        return None
    lexical = parent if parent.is_absolute() else Path(os.path.abspath(parent))
    resolved = _resolved_or_none(lexical)
    for candidate in (lexical, resolved):
        if candidate is None:
            continue
        best: int | None = None
        for root in roots:
            if candidate == root or root in candidate.parents:
                depth = len(candidate.parts) - len(root.parts)
                if best is None or depth < best:
                    best = depth
        if best is None:
            continue
        names = lexical.parts[len(lexical.parts) - best :] if best else ()
        anchor = lexical.parents[best - 1] if best else lexical
        return anchor, names
    # A count and a boolean only, never the path. Both containment tests failed
    # to get here; ``resolved`` tells an unresolvable parent from one that
    # resolved outside every root.
    logger.debug("link anchor not found: roots=%d resolved=%s", len(roots), resolved is not None)
    return None


def refuse_linked_parent(path: Path | str) -> None:
    """Public form of the planted-link refusal, for out-of-band stagers.

    ``atomic_write(restrict_to_owner=True)`` applies this automatically, and
    that chokepoint is where the guard normally lives. A secret writer that
    must stage its temp OUTSIDE the target's parent (a masked staging
    directory beside the target's) cannot route through ``atomic_write`` itself, so it
    calls this on the same paths its ``mkdir``/``mkstemp``/``replace`` will
    walk — BEFORE the mkdirs, which follow a planted link and would build the
    tree under its target. Raises ``OSError`` on refusal, like the private
    form.
    """
    _refuse_linked_parent(Path(path))


def anchored_parent(parent: Path | str) -> str | None:
    """Return *parent* with its trust anchor RESOLVED and the names below it LEXICAL.

    For a caller that pins the chain with one ``O_NOFOLLOW`` ``openat`` per
    component (:func:`pinned_fs.pin_parent`). That walk needs a path whose
    components it can open by name, and the obvious way to get one --
    ``Path(parent).resolve()`` -- defeats it: resolving follows a link planted
    below the anchor, so the walk is handed the link's TARGET and pins that
    directory faithfully, ``O_NOFOLLOW`` and all. Keeping those names lexical is
    what makes such a component fail its own open instead.

    The split is :func:`_link_trust_anchor`'s, so the policy for where "a link
    here is not ours" starts has one home. At or above the anchor a link is the
    operator's layout -- a symlinked ``$HOME``, a data home on another disk --
    and resolving there is both required and safe; below it every directory is
    one Kiro Crew created itself.

    ``None`` when *parent* is outside every owned root, or the anchor cannot be
    resolved. There is no trusted place to start the walk in either case, so the
    caller chooses what to do rather than being handed a path that looks
    anchored. A clean chain gives exactly what ``resolve()`` gives, because
    :func:`refuse_linked_parent` passing means the lexical names and the resolved
    ones name the same directories; the two answers part company only when a
    component is a link, which is the case worth refusing.
    """
    split = _link_trust_anchor(Path(parent))
    if split is None:
        return None
    anchor, names = split
    anchor_resolved = _resolved_or_none(anchor)
    if anchor_resolved is None:
        return None
    return str(anchor_resolved.joinpath(*names))


def _refuse_linked_parent(path: Path) -> None:
    """Refuse to write a secret whose parent chain passes through a link.

    ``mkdir(parents=True)``, ``mkstemp(dir=...)`` and ``os.replace`` all follow
    every component except the final one, so a symlink (or Windows junction)
    pre-planted at the destination's parent — or at any ancestor below the
    trust anchor — silently redirects the whole write: the secret lands under
    whatever the link points at, outside the sensitive-path fence that is the
    only real boundary against a same-UID reader, and the caller sees success.
    A per-caller check is whack-a-mole, so the refusal lives in the one helper
    every secret write already goes through.

    Two checks, because neither alone is sufficient:

    * an ``lstat`` walk over the components BELOW the anchor, which is the only
      thing that sees a Windows junction (``is_link_or_junction``, since
      ``islink`` reports False for one);
    * and the resolved parent must EQUAL the path rebuilt from the resolved
      anchor and those same names. Containment would not do: a link pointing at
      another directory INSIDE the owned tree resolves to a contained path and
      would pass while still landing the secret somewhere the caller never
      named. Equality also covers a redirect the walk cannot see, such as a
      reparse point a platform's ``realpath`` follows but ``islink`` misses.

    Only the parent CHAIN is checked. A link at the leaf is not a redirect:
    ``os.replace`` does not follow the final component, so it replaces the link
    itself with the new file (verified — the link's target keeps its old
    contents), which is the same outcome as writing over a regular file.

    lstat-based, so it is not race-free: a link planted between this check and
    the ``mkstemp`` below still wins. Closing that would need an ``O_NOFOLLOW``
    descent with a directory handle per component, which ``tempfile`` cannot be
    driven through. ``memory.py``'s lock-path check states the same limitation
    for the same reason; refusing a link that is ALREADY there removes the
    pre-planting shape the report is about, which is the shape an attacker can
    set up at leisure.
    """
    parent = path.parent
    split = _link_trust_anchor(parent)
    if split is None:
        # Outside every directory Kiro Crew creates, a link is indistinguishable
        # from the operator's own layout, so the walk stops at the first
        # ancestor that ALREADY exists: everything below that is a directory
        # this write would create itself, so a link there cannot be ours, while
        # everything above it is pre-existing layout we do not get to judge (a
        # symlinked ``/tmp`` on macOS is exactly that).
        for component in (parent, *parent.parents):
            _refuse_if_link(path, component)
            if component.exists():
                return
        return
    anchor, names = split
    current = anchor
    for name in names:
        current = current / name
        _refuse_if_link(path, current)
    anchor_resolved = _resolved_or_none(anchor)
    resolved_parent = _resolved_or_none(parent)
    if anchor_resolved is None or resolved_parent is None:
        raise OSError(
            f"refusing to write {path}: its parent chain cannot be resolved, so "
            "the write cannot be shown to land where it was named."
        )
    expected = anchor_resolved.joinpath(*names)
    # ntpath.realpath keeps the \\?\ prefix on a missing directory when its
    # re-probe fails with a different winerror, which a concurrent mkdir of the
    # same chain causes; the prefixed and plain spellings name one directory.
    strip = platform_compat.strip_extended_length_prefix
    if strip(resolved_parent) != strip(expected):
        raise OSError(
            f"refusing to write {path}: its parent resolves to {resolved_parent} "
            f"rather than {expected}, so the write would land somewhere it was "
            "not named. Replace the redirecting link with a real directory."
        )


def _refuse_if_link(path: Path, component: Path) -> None:
    """Raise when *component* of *path*'s parent chain is a link or junction."""
    if platform_compat.is_link_or_junction(component):
        raise OSError(
            f"refusing to write {path}: its parent {component} is a symlink or "
            "junction, so the write would land at the link's target instead. "
            "Replace the link with a real directory."
        )


def _read_source_xattrs(source_fd: int, path: Path) -> list[tuple[str, bytes]]:
    """Read the CARRIABLE xattrs off *source_fd*, or refuse.

    Only attributes :func:`_should_carry_xattr` admits are read at all, so a
    privilege-bearing value (``security.capability``) or an integrity signature
    over the OLD bytes (``security.ima``/``security.evm``) is never captured, and
    so cannot be replayed onto the fresh inode by :func:`_carry_xattrs`. Filtering
    HERE rather than at the write is deliberate: it makes "we do not carry this"
    a property of what was collected instead of a branch a later edit can miss.

    Read from the DESCRIPTOR, never by name: a by-name ``listxattr(path)``
    re-resolves the whole path, so an ancestor swapped mid-save makes the lookup
    fail (or read a different file's attributes) while the rename still lands on
    the original. This mirrors ``hooks.safe_write_file_nolink``, which reads from
    its open fd for the same reason.

    A filesystem that does not support xattrs at all is NOT an error: there is
    nothing on the source to lose. Any OTHER failure means we cannot know what we
    would be dropping, so it refuses (raises) rather than installing a
    replacement that might silently drop the owner's ACL -- a lookup failure is
    not "there are none".

    On platforms without ``os.listxattr``/``getxattr`` (Windows, and macOS
    typeshed under ``mypy --platform linux``) there are no xattrs to read, so this
    returns an empty list; macOS's extended ACL is carried by :func:`_stage_temp`.
    """
    if not ACCESS_CONTROL_XATTRS_SUPPORTED:
        return []
    collected: list[tuple[str, bytes]] = []
    try:
        for attr in os.listxattr(source_fd):
            if not _should_carry_xattr(attr):
                continue
            collected.append((attr, os.getxattr(source_fd, attr)))
    except OSError as exc:
        if exc.errno in _XATTR_UNSUPPORTED_ERRNOS:
            return []
        raise OSError(
            exc.errno,
            f"refusing to write {path}: could not read the source file's extended "
            f"attributes ({exc}), so a replacement could silently drop access controls",
        ) from exc
    return collected


def _carry_xattrs(dest_fd: int, xattrs: list[tuple[str, bytes]], path: Path) -> None:
    """Reproduce *xattrs* onto *dest_fd*, refusing on a lost access control.

    *xattrs* has already been narrowed to the carriable set by
    :func:`_read_source_xattrs`, so nothing privilege- or integrity-bearing
    reaches this loop. What is left splits by what the attribute DOES, matching
    ``safe_write_file_nolink``:

    * a POSIX ACL (``system.posix_acl_access``/``_default``) that fails to copy is
      a security regression -- the rename would install an inode the owner has
      protected LESS than the one it replaced -- so the write is REFUSED (the
      caller's ``except BaseException`` cleans up the temp file and leaves the
      original untouched);
    * an informational ``user.*`` attribute is best effort, because failing
      closed there would break every save on a filesystem that simply cannot
      store xattrs, which is worse than losing a tag.
    """
    if not ACCESS_CONTROL_XATTRS_SUPPORTED:
        return
    for attr, value in xattrs:
        try:
            os.setxattr(dest_fd, attr, value)
        except OSError as exc:
            if _is_access_control_xattr(attr):
                raise OSError(
                    exc.errno,
                    f"refusing to write {path}: could not carry access-control "
                    f"attribute {attr!r} onto the replacement",
                ) from exc
            continue  # informational attribute -- keep going


def atomic_write(
    path: Path | str,
    content: str | bytes,
    *,
    fsync: bool = False,
    mode: int | None = None,
    newline: str | None = None,
    restrict_to_owner: bool = False,
    restrict_on_error: RestrictErrorPolicy = "raise",
    preserve_access_control_from: int | None = None,
    parent_dir_fd: int | None = None,
    replace_budget_s: float | None = None,
    on_staged: Callable[[int], None] | None = None,
    preserve_windows_dacl: bool = False,
    group: int | None = None,
) -> None:
    """Write *content* to *path* atomically via unique temp file + rename.

    Uses ``tempfile.mkstemp`` so concurrent writers never collide on the
    same temp filename — or, with a pinned parent (*parent_dir_fd* below),
    ``_mkstemp_at``, which gives the same collision-free guarantee through an
    ``O_EXCL`` retry loop relative to the descriptor.  On error the temp file is
    cleaned up.

    *content* may be ``str`` (written UTF-8 encoded in text mode) or ``bytes``
    (written verbatim in binary mode). Binary mode exists for callers whose
    payload is not text at all — a compiled helper binary, an archive — which
    would otherwise hand-roll the temp-write-and-rename and silently miss the
    Windows rename retry above.

    *mode* sets explicit permissions (e.g. ``0o600`` for secrets).
    ``None`` (default) applies umask-based permissions (matching ``open()``),
    except for a target inside the data home, which defaults to ``0o600`` with
    any directory this call creates there at ``0o700``
    (:mod:`kiro_crew.owner_only_files`).

    *newline* is passed straight to ``open()``. The default (``None``) applies
    universal-newline translation, which rewrites ``\\n`` to ``\\r\\n`` on
    Windows. Pass ``""`` when the content must land on disk byte-for-byte —
    e.g. a document that is read back, edited and saved again, where
    translation on every save would accumulate carriage returns. It is
    meaningless for ``bytes`` content, which is never translated, so passing
    both raises rather than silently ignoring the argument.

    *restrict_to_owner* locks the file down to its owner for secret-bearing
    payloads (credentials, HMAC keys, tokens). It is NOT the same as
    ``mode=0o600``: ``fchmod_safe`` is a documented no-op on Windows, so
    ``mode`` alone leaves a Windows temp readable at its inherited DACL for the
    whole write. This applies
    :func:`platform_compat.restrict_to_owner` to the temp file BEFORE any
    content reaches it — the ordering the hand-rolled sites already use — so
    the secret never exists in a world-readable file. It also implies
    ``0o600`` on POSIX, hence the conflict check below: passing a wider
    explicit *mode* alongside it is a caller bug, and narrowing it silently
    would hide that. It further implies :func:`_refuse_linked_parent`: a secret
    writer must never follow a link, because a pre-planted parent symlink or
    junction redirects the whole write to a location the caller never named.

    *restrict_on_error* selects what happens when that lockdown fails, and only
    means anything alongside ``restrict_to_owner=True``. The default ``"raise"``
    refuses to write a secret it cannot protect. ``"warn"`` logs and writes
    anyway, for the callers whose own comments say the write matters more than
    the permissions: ``sel.py`` must not brick SecurityEventLog init on a
    read-only filesystem, and ``dashboard/refresh_tokens.py`` must not drop
    refresh-token reuse-detection state. Note the asymmetry the two platforms
    give ``"warn"``: on POSIX ``restrict_to_owner`` is ``chmod(0o600)``, which
    the ``fchmod_safe`` below repeats, so the file still lands at ``0o600``
    after a warn; on Windows ``fchmod_safe`` is a no-op, so a warn genuinely
    publishes the file under its inherited ACL. That is the exposure those
    callers accept today, stated rather than implied.

    *preserve_access_control_from* is an OPEN file descriptor for the file being
    replaced. When given, the source's extended attributes are read from that
    descriptor BEFORE staging and reproduced on the replacement inode before the
    rename. ``mode=`` alone carries permission BITS only, so a named POSIX ACL
    (stored in ``system.posix_acl_access``/``_default``) the owner set is
    otherwise dropped the moment a fresh inode is installed, handing back
    a file protected more narrowly than the one it replaced. What is carried is an
    ALLOWLIST -- those two names plus informational ``user.*`` -- and privileged
    namespaces are deliberately excluded, because the replacement holds content
    the CALLER supplied: see :data:`_CARRIED_ACCESS_CONTROL_XATTRS`. The rest of
    the policy mirrors
    ``hooks.safe_write_file_nolink``: an access-control attribute that cannot be
    carried REFUSES the write (the original is left untouched); an informational
    ``user.*`` attribute is best effort; a filesystem with no xattrs at all
    (``ENOTSUP``/``EOPNOTSUPP``/``ENOSYS``) is nothing to carry, not an error; any
    OTHER read failure is a refusal, because a failed lookup is not proof that
    there are none. Reading from the descriptor rather than by name keeps the
    read pinned to the inode the caller validated. The carry is ADDITIVE to
    ``mode=``, not a replacement. On macOS, whose ACLs are not xattrs, the
    descriptor's extended ACL is copied onto the staged file before any content
    is written (:func:`kiro_crew.macos_acl.copy_extended_acl`), under the same
    rules: none, or a volume without ACLs, is nothing to carry, and any other
    failure to read or set it REFUSES the write.

    *parent_dir_fd* is an OPEN descriptor for the destination's directory,
    already pinned component-by-component by the caller (``pinned_fs`` supplies
    the walk). When given on a platform that can stage and rename through a
    descriptor (:func:`pinned_parent_replace_supported`), the temp file is
    created with ``os.open(name, O_CREAT|O_EXCL|O_NOFOLLOW, dir_fd=)`` and the
    publishing rename is ``renameat`` -- both ends relative to that descriptor --
    so neither the temp creation nor the rename re-resolves the parent by name and
    an ancestor swapped after the caller's validation cannot redirect the write.
    ``None`` (default) keeps the by-name ``mkstemp`` + rename floor exactly as
    before, and that is what a platform lacking the descriptor-relative syscalls
    must pass: it is the same platform that cannot pin a directory at all, so the
    floor adds no exposure the declared by-name traversal does not already carry.
    A descriptor handed in where :func:`pinned_parent_replace_supported` is False is
    REFUSED rather than ignored — a caller that walked a parent and passed the
    result believes the write is pinned, so quietly staging and renaming by name
    instead would leave that belief wrong and nothing would say so. Callers ask
    both probes (``pinned_fs.supports_pinned_walk()`` for the walk that produces
    the descriptor, this module's for the write that consumes it) and pass ``None``
    when either is False, which is why the refusal is unreachable in normal
    operation and fires only on probe drift. The destination's own name still comes
    from *path*; only the directory it is resolved through is pinned. It is also
    REFUSED alongside *restrict_to_owner*, whose lockdown is applied to the staged
    file by name and so cannot address a descriptor-relative temp.

    *replace_budget_s* is forwarded to the publishing rename
    (:func:`publish_replacement` -> :func:`replace_with_retry`) on the by-name
    route. ``None`` (default) keeps the count-based Windows retry every caller
    had before; a value gives the rename an elapsed-time budget to survive a
    held reader, which the transcript rewrites pass. It applies only to the
    by-name route: a pinned-parent publish is ``renameat`` and does not go
    through ``replace_with_retry``, and no transcript caller pins a parent, so
    a budget alongside *parent_dir_fd* would silently do nothing -- it is
    REFUSED there rather than ignored.

    *on_staged* is called with the staged file's open descriptor once its content
    is complete and before the rename publishes it. It names the exact object that
    will appear at *path*, which a stat of *path* after the rename cannot: another
    writer may have replaced it by then. An exception it raises aborts the write
    like any other staging failure.

    *group* is the gid the staged file gets before its mode and content (POSIX
    only). Left ``None`` with *preserve_access_control_from*, it is that source's
    group, so a mode carried from the old file names the same group it did. A
    chown the filesystem refuses keeps the folder's group, as before. On macOS a
    write whose mode has no group or other bits and no ACL source also empties the
    temp file's extended ACL, so a grant the folder hands down does not reach an
    owner-only file; a volume that refuses that call keeps it.

    *preserve_windows_dacl* is the Windows half of the carry above, which covers
    POSIX xattrs and the macOS extended ACL only. On Windows the existing file's
    own DACL is read by name before staging and copied exactly onto the temp
    before any content, so the replacement never takes its folder's wider grants.
    A read or apply failure refuses the write and leaves the original untouched.
    Elsewhere the flag does nothing.
    """
    binary = isinstance(content, bytes)
    if binary and newline is not None:
        raise TypeError("newline is a text-mode concept and cannot apply to bytes content")
    if restrict_to_owner and mode is not None and mode != 0o600:
        raise ValueError(f"restrict_to_owner implies 0o600; refusing to also honour mode={mode:#o}")
    if restrict_on_error != "raise" and not restrict_to_owner:
        # Reject rather than ignore: a caller passing this without asking for the
        # lockdown believes they configured a failure policy for something that
        # never runs, which reads as "permissions are handled" at the call site.
        raise ValueError(
            f"restrict_on_error={restrict_on_error!r} is meaningless without "
            "restrict_to_owner=True"
        )
    if restrict_to_owner and parent_dir_fd is not None:
        # Rejected rather than silently reconciled. The lockdown below is applied
        # to the staged file BY NAME (platform_compat.restrict_to_owner takes a
        # path, and its Windows half has no descriptor form), while a pinned
        # parent's temp name is a bare component addressed only through the
        # descriptor. Handing that bare name to a path-based chmod resolves it
        # against the process CWD, so it would tighten some unrelated file -- or
        # nothing -- and then publish a secret at the umask default.
        raise ValueError(
            "restrict_to_owner cannot be combined with parent_dir_fd: the "
            "owner-only lockdown is applied to the staged file by name"
        )
    if replace_budget_s is not None and parent_dir_fd is not None:
        # Refused rather than ignored. The budget rides the ``replace_with_retry``
        # rename on the by-name route; a pinned-parent publish renames with
        # ``renameat`` and never touches that helper, so honouring the budget
        # there is impossible and silently dropping it would leave a caller
        # believing the held-reader wait applies when it does not.
        raise ValueError(
            "replace_budget_s cannot be combined with parent_dir_fd: the retry "
            "budget applies only to the by-name publishing rename"
        )
    if parent_dir_fd is not None and not pinned_parent_replace_supported():
        # Refused rather than degraded. The caller pinned a parent chain
        # component-by-component and handed the descriptor over; staging and
        # renaming by name anyway would answer that with an unpinned write while
        # every caller-side comment, spec line and test claims the opposite. A
        # capability the caller can ask about before it walks anything is a
        # caller-side gate, so this is the drift alarm for it, not the fallback.
        raise ValueError(
            "parent_dir_fd requires descriptor-relative open and rename "
            "(pinned_parent_replace_supported() is False on this platform); pass "
            "None to take the by-name floor instead of an unpinned write"
        )
    # restrict_to_owner wins: fchmod must not widen the file back to the umask
    # default after the lockdown has been applied.
    effective_mode = 0o600 if restrict_to_owner else mode
    path = Path(path)
    # Inside the data home the default is owner-only, not the umask: transcripts,
    # stores and config live there, and the policy is 0600 files / 0700 dirs
    # (kiro_crew.owner_only_files). Only the DEFAULT changes -- an explicit
    # *mode* still wins, so a caller that needs an executable or a shared file
    # says so. mkstemp already creates the temp 0600, so the published file is
    # never readable by others at any point.
    in_data_home = is_owner_only_target(path)
    if effective_mode is None and in_data_home:
        effective_mode = OWNER_ONLY_FILE_MODE
    # Read the source's access-control xattrs BEFORE staging. A refusal here
    # (a lookup failure that is not "this filesystem has none") must abort before
    # any temp file exists, so there is nothing to clean up and the original is
    # untouched.
    src_xattrs: list[tuple[str, bytes]] = []
    if preserve_access_control_from is not None:
        src_xattrs = _read_source_xattrs(preserve_access_control_from, path)
    src_dacl: bytes | None = None
    if preserve_windows_dacl and sys.platform == "win32":
        src_dacl = windows_acl.read_carried_dacl(path)
    if restrict_to_owner:
        # Before the mkdir: mkdir(parents=True) walks THROUGH a planted link and
        # would create the missing directories under its target, so checking
        # after it would find a tree the write itself had already built.
        _refuse_linked_parent(path)
    # A pinned parent descriptor stages and renames through the fd the caller
    # already walked; without one the by-name mkstemp + rename is the floor. There
    # is no third state: a descriptor this platform cannot use was refused above.
    pin = parent_dir_fd
    tmp = _stage_temp(
        path,
        content,
        fsync=fsync,
        mode=effective_mode if effective_mode is not None else _get_default_mode(),
        newline=newline,
        in_data_home=in_data_home,
        restrict_to_owner=restrict_to_owner,
        restrict_on_error=restrict_on_error,
        src_xattrs=src_xattrs,
        acl_source=preserve_access_control_from,
        pin=pin,
        on_staged=on_staged,
        src_dacl=src_dacl,
        group=(
            os.fstat(preserve_access_control_from).st_gid
            if group is None and preserve_access_control_from is not None
            else group
        ),
    )
    if pin is None:
        # Inside a try of its own, so an interrupt that lands after staging
        # returned and before publish_replacement enters its own try still
        # removes the temp file. Unlinking a name publish_replacement already
        # removed is a no-op.
        try:
            publish_replacement(tmp, path, budget_s=replace_budget_s)
        except BaseException:
            _unlink_temp(tmp, None, acl_carried=preserve_access_control_from is not None)
            raise
        return
    try:
        # renameat, both ends relative to the pinned parent: neither the temp
        # name nor the destination name is re-resolved from the root, so an
        # ancestor swapped after the caller's walk cannot redirect the
        # publish. os.rename overwrites an existing destination on POSIX, so
        # the replace semantics hold; os.replace is not in supports_dir_fd on
        # every interpreter, os.rename is (pinned_parent_replace_supported
        # probes rename for exactly this reason).
        os.rename(
            os.path.basename(tmp),
            path.name,
            src_dir_fd=pin,
            dst_dir_fd=pin,
        )
    except BaseException:
        _unlink_temp(tmp, pin, acl_carried=preserve_access_control_from is not None)
        raise


def _unlink_temp(tmp: str, pin: int | None, *, acl_carried: bool = False) -> None:
    """Remove a staged temp file, ignoring one that is already gone."""
    try:
        if pin is None:
            os.unlink(tmp)
        else:
            # Removed relative to the same pinned descriptor the temp was
            # created under, so cleanup cannot reach a different file even if
            # the parent name has since been swapped.
            os.unlink(os.path.basename(tmp), dir_fd=pin)
    except PermissionError:
        # A deny-delete entry the macOS carry copied onto the temp refuses its
        # removal too, so make the temp owner-only, empty its ACL and remove it;
        # the ACL is set back if the removal is still refused.
        if acl_carried and platform_compat.IS_MACOS:
            try:
                macos_acl.unlink_clearing_acl(
                    tmp if pin is None else os.path.basename(tmp), dir_fd=pin
                )
            except OSError:
                pass
    except OSError:
        pass


def _make_parent(parent: Path, *, in_data_home: bool) -> None:
    """Create *parent* and its missing ancestors."""
    if in_data_home:
        # Every directory this creates inside the data home is born 0700;
        # Path.mkdir(parents=True) would create the intermediate ones 0755.
        mkdirs_owner_only(parent)
    else:
        parent.mkdir(parents=True, exist_ok=True)


def _stage_temp(
    path: Path,
    content: str | bytes,
    *,
    fsync: bool,
    mode: int,
    newline: str | None,
    in_data_home: bool,
    restrict_to_owner: bool,
    restrict_on_error: RestrictErrorPolicy,
    src_xattrs: list[tuple[str, bytes]],
    acl_source: int | None,
    pin: int | None,
    on_staged: Callable[[int], None] | None = None,
    src_dacl: bytes | None = None,
    group: int | None = None,
) -> str:
    """Write *content* to a new temp file beside *path*, closed; return its name.

    The one staging sequence behind :func:`atomic_write` and
    :func:`stage_replacement`. Every step that can fail (the macOS ACL carry from
    *acl_source*, the lockdown, ``fchmod``, the write, the xattr carry, the
    ``fsync`` and the ``close``) runs inside one
    protected region, so whichever of them raises, the descriptor is released and
    the temp file removed before the error propagates. The caller only ever
    receives the name of a complete, closed file.
    """
    if pin is None:
        _make_parent(path.parent, in_data_home=in_data_home)
        if platform_compat.IS_WINDOWS:
            fd, tmp = _mkstemp_by_name(str(path.parent))
        else:
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    else:
        fd, tmp = _mkstemp_at(pin)
    try:
        if acl_source is not None and platform_compat.IS_MACOS:
            # Before any content, so the bytes never sit under only the entries
            # the folder hands down.
            macos_acl.copy_extended_acl(acl_source, fd)
        if restrict_to_owner:
            # Before fdopen, matching the shipping order in webhooks.py and
            # mcp_gateway/rewriter.py: the DACL lands while the file is still
            # empty, so a secret never exists in a readable file. tmp is a full
            # path here because parent_dir_fd is refused with this flag above.
            try:
                platform_compat.restrict_to_owner(tmp)
            except OSError:
                if restrict_on_error == "raise":
                    raise
                # Logs the DESTINATION path, never the temp name and never
                # *content*. The temp name is an internal detail an operator
                # cannot act on; the destination is the file whose permissions
                # they need to check.
                logger.warning(
                    "SECURITY: atomic_write: could not apply owner-only permissions to %s; "
                    "writing it anyway per restrict_on_error='warn' — the file "
                    "may be readable by other users",
                    path,
                    exc_info=True,
                )
        if src_dacl is not None:
            # Same spot as the lockdown above, so the content never sits under
            # the folder's wider DACL. Windows only, where pin is always None.
            windows_acl.apply_carried_dacl(tmp, src_dacl)
        if group is not None and platform_compat.IS_POSIX:
            # The source's group, before the mode below names what that group may
            # do. A chown the filesystem or the group refuses keeps the folder's
            # group, as before.
            with contextlib.suppress(OSError):
                os.fchown(fd, -1, group)
        # No-op on Windows (no POSIX permission bits / os.fchmod).
        platform_compat.fchmod_safe(fd, mode)
        if acl_source is None and platform_compat.IS_MACOS and not mode & 0o077:
            # An owner-only write must not keep a grant the folder hands down.
            # A volume that refuses the call keeps it, as before.
            with contextlib.suppress(OSError):
                macos_acl.clear_extended_acl(fd)
        # Carry the source's access-control xattrs onto the replacement inode
        # BEFORE the content, so the bytes never sit under only the mode bits (a
        # POSIX ACL's mask reads as group permission until the ACL itself lands).
        # A refusal raises out to the except below, which reclaims the temp file
        # and leaves the original in place.
        if src_xattrs:
            _carry_xattrs(fd, src_xattrs, path)
        _write_all(fd, _encode(content, newline=newline), path)
        if fsync:
            os.fsync(fd)
        if on_staged is not None:
            on_staged(fd)
        # Close BEFORE the rename: on Windows os.replace cannot swap a file that
        # still has an open handle. Give up ownership of fd first, so a close
        # that itself fails is not retried below; its error still removes the
        # temp file, because a file whose close reported an error is not one
        # this call can vouch for.
        fd, open_fd = -1, fd
        os.close(open_fd)
    except BaseException:
        # BaseException, not Exception. Hand-rolled writers this helper
        # replaced (``webhooks.write_json_atomic`` among them) already cleaned
        # up under ``except BaseException``, so catching only ``Exception``
        # would leave a temp file behind on Ctrl-C where the original removed it.
        #
        # Propagation is unchanged: the exception is re-raised untouched, so
        # KeyboardInterrupt and SystemExit still reach the caller. A close of
        # the orphaned descriptor that fails here is swallowed, so it can
        # neither replace that exception nor skip the unlink after it.
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        _unlink_temp(tmp, pin, acl_carried=acl_source is not None)
        raise
    return tmp


def stage_replacement(
    path: Path | str,
    content: str | bytes,
    *,
    mode: int | None = None,
    on_staged: Callable[[int], None] | None = None,
) -> str:
    """Write *content* to a new, synced temp file beside *path*; return its name.

    The staging half of ``atomic_write(path, content, fsync=True)`` on its default
    by-name route: both run :func:`_stage_temp`, so the temp location, mode,
    newline handling and failure cleanup are one implementation. It is split off
    so the expensive part, the write and the ``fsync``, can run before a caller
    takes the lock it needs only for the rename. The caller then calls
    :func:`publish_replacement` or :func:`discard_replacement`, always one of them.
    On any failure here, the close included, the temp file is removed and the
    error raised. An explicit *mode* wins over the default, as in ``atomic_write``.
    *on_staged* gets the open descriptor after *content* is written and may
    append more bytes; the one ``fsync`` runs after it.
    """
    path = Path(path)
    in_data_home = is_owner_only_target(path)
    if mode is None:
        mode = OWNER_ONLY_FILE_MODE if in_data_home else _get_default_mode()
    then_sync: Callable[[int], None] | None = None
    if on_staged is not None:
        extend = on_staged

        def extend_then_sync(fd: int) -> None:
            extend(fd)
            os.fsync(fd)

        then_sync = extend_then_sync
    return _stage_temp(
        path,
        content,
        fsync=on_staged is None,
        on_staged=then_sync,
        mode=mode,
        newline=None,
        in_data_home=in_data_home,
        restrict_to_owner=False,
        restrict_on_error="raise",
        src_xattrs=[],
        acl_source=None,
        pin=None,
    )


def publish_replacement(staged: str, path: Path | str, *, budget_s: float | None = None) -> None:
    """Rename a staged file over *path* (the retrying rename).

    ``atomic_write``'s by-name route publishes through here too. A failed rename
    removes the staged file, or on Windows on the event loop schedules that, before
    raising (:func:`_unlink_held_staged`). *budget_s* is forwarded to :func:`replace_with_retry`:
    unset keeps the count-based Windows retry, set gives the rename the elapsed-time
    budget a transcript rewrite needs against a held reader.
    """
    try:
        replace_with_retry(staged, path, budget_s=budget_s)
    except BaseException:
        _unlink_held_staged(staged)
        raise


def _unlink_held_staged(staged: str) -> None:
    """Remove a failed rename's staged file, retrying the count arm's Windows window.

    One unlink meets the hold that refused the rename. On the event loop the retry runs on
    the default executor (as in ``history_locks``), or is one plain try once that executor is
    shut down; a copy still held after the window gets a pathless warning.
    """

    def remove() -> None:
        try:  # dst only labels the debug lines, so the path stays out of the log
            _retry_sharing_window(lambda tmp, _: os.unlink(tmp), staged, "a staged temp file")
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("could not remove a failed publish's staged temp file; left in place")

    if not platform_compat.IS_WINDOWS:
        _unlink_temp(staged, None)
    elif not on_event_loop():
        remove()
    else:
        try:  # a shut-down executor raises: never let that replace the caller's error
            fut = asyncio.get_running_loop().run_in_executor(None, remove)
            fut.add_done_callback(lambda f: f.exception())
        except RuntimeError:
            _unlink_temp(staged, None)


def discard_replacement(staged: str) -> None:
    """Remove a :func:`stage_replacement` file that will not be published."""
    _unlink_temp(staged, None)


def atomic_write_at(
    dir_fd: int,
    name: str,
    content: str | bytes,
    *,
    fsync: bool = False,
    mode: int | None = None,
) -> None:
    """Atomically replace one leaf under an already-pinned directory descriptor.

    The caller owns parent traversal and keeps *dir_fd* open for the whole
    transaction. A private ``O_EXCL|O_NOFOLLOW`` temporary is written and renamed
    to *name* relative to that SAME descriptor, so neither an ancestor swap nor a
    planted final symlink can redirect content to another inode. POSIX-only by
    design: the callers need descriptor-relative traversal, which Windows does
    not expose and Kiro Crew's pod backend does not use there.
    """
    if not platform_compat.IS_POSIX:
        raise NotImplementedError("descriptor-relative atomic writes require POSIX dir_fd support")
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError(f"atomic_write_at needs one leaf name, got {name!r}")

    tmp_name = f".{name}.{os.getpid()}.{os.urandom(8).hex()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)
    try:
        platform_compat.fchmod_safe(fd, mode if mode is not None else _get_default_mode())
        _write_all(fd, _encode(content, newline=None), Path(name))
        if fsync:
            os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_name, dir_fd=dir_fd)
        except OSError:
            pass
        raise


def rewrite_in_place(
    path: Path | str, content: str | bytes, *, restrict_to_owner: bool = False
) -> None:
    """Write *content* into the file at *path*, keeping its inode. Owner-only (0600).

    For a record a running Linux sandbox bind-mounts read-only: a rename over a
    mount point in another namespace detaches the mount there, so
    :func:`atomic_write` would leave the new file writable inside that sandbox.
    An absent record is created with ``O_EXCL`` and written the same way, so a
    name created first is opened, never renamed over. A symlink, reparse point or
    hard-linked record is refused, never followed. *restrict_to_owner* is
    ``atomic_write``'s: a linked parent is refused and the fail-loud lockdown (the
    Windows DACL) lands before any content does. A write that fails tries to put
    the previous bytes back before the error propagates; a record it created goes
    back to ``{}``. A created record is never removed again: a sandbox spawned
    meanwhile may already have sealed it.

    Not crash-atomic: a reader racing the write, or a crash inside it, can see a
    torn record (empty, for a record one ``write`` holds). Only a store whose reader
    fails soft to its narrow answer may use it, and the caller serializes its own
    writes.
    """
    path = Path(path)
    data = _encode(content, newline=None)
    if restrict_to_owner:
        _refuse_linked_parent(path)
    _make_parent(path.parent, in_data_home=is_owner_only_target(path))
    base = os.O_RDWR | getattr(os, "O_BINARY", 0)
    base |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    created = False
    try:
        fd = os.open(path, base | os.O_CREAT | os.O_EXCL, OWNER_ONLY_FILE_MODE)
        created = True
    except FileExistsError:
        named = os.lstat(path)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(named.st_mode) or (getattr(named, "st_file_attributes", 0) & reparse):
            raise OSError(
                f"refusing to rewrite {path.name}: it is a link; replace it with a regular file"
            ) from None
        if not stat.S_ISREG(named.st_mode):  # a FIFO or device is never opened
            raise OSError(f"refusing to rewrite {path.name}: not a regular file") from None
        fd = os.open(path, base)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(
                f"refusing to rewrite {path.name}: not a single-link regular file; remove "
                "its other hard links (a hard-link backup, or a leftover temp file beside it)"
            )
        named = os.lstat(path)
        if (named.st_dev, named.st_ino) != (st.st_dev, st.st_ino):
            raise OSError(f"refusing to rewrite {path.name}: it changed while opening")
        if platform_compat.IS_POSIX:
            os.fchmod(fd, OWNER_ONLY_FILE_MODE)  # fail-loud, and on the open inode
        elif restrict_to_owner:
            platform_compat.restrict_to_owner(path)
        # A record this call created rolls back to the document a sandbox spawn
        # pre-creates, which every caller reads as absent; zero bytes would read as
        # corrupt and refuse the next save.
        # shortcut: a literal, right for the three JSON switches using this writer;
        # take it as an argument when a store with another absent document adopts it.
        previous = b"{}\n" if created else b""
        while len(previous) < st.st_size:
            chunk = os.read(fd, st.st_size - len(previous))
            if not chunk:
                break
            previous += chunk
        try:
            _overwrite(fd, data, path)
            os.fsync(fd)
        except BaseException:
            try:
                _overwrite(fd, previous, path)
                os.fsync(fd)
            except OSError:
                pass  # the error that started the rollback is the one to report
            raise
    finally:
        os.close(fd)


def _overwrite(fd: int, data: bytes, path: Path) -> None:
    """Replace the whole content of the open file *fd* with *data*."""
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    _write_all(fd, data, path)
