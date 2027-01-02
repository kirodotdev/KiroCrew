"""Symlink-resolution worker, run as a SCRIPT in its own interpreter.

NOT PART OF THE POOL. This is :mod:`kiro_crew.subprocess_pool`'s first consumer:
the pool is a general primitive for syscall-shaped work, and this file is the six
ops the sensitive-path resolver (:mod:`kiro_crew.security.paths_resolver`) asks of it.  It
lives beside that resolver because the resolver is the only thing that knows what
its answers mean.  Read the pool's own contract as the generic thing, and read this
as an example of meeting it.

Launched as ``python -S <this file>`` by :mod:`kiro_crew.subprocess_pool.executor`;
the child never imports it.  Running it as a script rather than as ``-m
kiro_crew.security._child_realpath`` is the whole point: importing it as a module
would execute ``kiro_crew/__init__.py`` first and drag the gateway's dependency
graph into a process whose reason for existing is to start in about ten
milliseconds.  So this file imports STDLIB ONLY, and nothing here may ever import
``kiro_crew`` -- a violation does not fail loudly, it just makes every child start
cost seconds instead of milliseconds.  The gateway's resolver does import five names
from here, :func:`realpaths_sharing_folders`, :func:`realpaths_of_files_in_folders`,
:func:`long_name_spelling`, :func:`has_short_name` and :func:`non_folders`, so a path resolved in the gateway
and one resolved in the child are read the same way.

It answers questions about where a path leads, in six shapes: "what are the
symlink-resolved spellings of this path" (one candidate), those and the path normalized,
with each Windows 8.3 short name spelled as its folder lists it (a deny-side candidate on
WSL), "what is the ``realpath`` of each of these paths" (the anchor rebuild, a few hundred
paths in one frame so the parent pays one round trip rather than one per anchor), and the
same for files a loader opens as written (a named policy file), and "which of these
paths name something that is not a folder" (a configured folder setting), and "do these two
spellings name one folder" (a case- or Unicode-form-only difference).  It does not
execute, compile, import or evaluate anything derived from the request; the only
thing it does with the bytes it is handed is hand them to ``os.path.realpath``,
``os.path.normpath``, ``os.path.isdir``, ``os.lstat``, ``os.stat``, ``pathlib.Path.resolve`` and, for a
short name, ``os.scandir`` of the folder that holds it.  That is the trust boundary: the child is
strictly less capable than its parent, so a malicious path cannot do more here than it
could in the thread this replaces.

Framing is a 4-byte big-endian length prefix in both directions, NEVER a newline
terminator: a POSIX filename may contain ``\\n``, and a newline-framed protocol
would let a crafted name split one request into two and shift every later answer
onto the wrong path.  Path bytes cross the wire as bytes -- ``os.fsencode`` on the
way in, ``os.fsdecode`` on the way out -- so a name that is not valid UTF-8
round-trips through surrogateescape unchanged instead of being replaced.
"""

from __future__ import annotations

import os
import pathlib
import struct
import sys

# Protocol constants.  Mirrored in ``subprocess_pool``; the two copies are pinned
# against each other by ``test_protocol_round_trips``.  They are duplicated
# rather than shared because sharing them would mean importing a ``kiro_crew``
# module here, which is the one thing this file may not do.
_LEN = struct.Struct(">I")
_REQ_HEADER = struct.Struct(">IB")  # request id, op code

OP_REALPATH_SPELLINGS = 1
OP_REALPATH_MANY = 2
OP_REALPATH_FILE_IN_FOLDER = 3
OP_LONG_NAME_SPELLINGS = 4
OP_NON_FOLDERS = 5
OP_SAME_FOLDER = 6

STATUS_OK = 0
STATUS_ERROR = 1

# The file-type bits of ``st_mode`` and the value a symbolic link carries in them
# (``stat.S_IFMT`` and ``stat.S_IFLNK``), spelled here so this file's imports stay the
# four it starts with.
_S_IFMT = 0o170000
_S_IFLNK = 0o120000


def _read_exactly(stream, count: int) -> bytes | None:
    """*count* bytes from *stream*, or ``None`` at a clean end of input.

    A short read is not an error on a pipe, so this loops.  ``None`` means the
    parent closed its end, which is the child's ordinary shutdown signal.
    """
    chunks: list[bytes] = []
    remaining = count
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def realpath_spellings(raw_path: bytes) -> list[bytes]:
    """The resolved spellings of *raw_path*, as filesystem bytes.

    Deliberately mirrors ``security.paths._resolved_spellings``, including WHICH
    exceptions are swallowed per spelling, because the parent substitutes this for
    that function and a different exception set would change which paths end up
    with no resolved form -- and a path with no resolved form is refused.
    """
    out: list[bytes] = []
    seen: set[bytes] = set()
    text = os.fsdecode(raw_path)

    def _add(value: str) -> None:
        encoded = os.fsencode(value)
        if encoded not in seen:
            seen.add(encoded)
            out.append(encoded)

    try:
        _add(os.path.realpath(text))
    except (OSError, ValueError):
        pass
    try:
        _add(str(pathlib.Path(text).resolve()))
    except (OSError, ValueError, RuntimeError):
        pass
    return out


def _listed_name(folder: str, name: str) -> str:
    """The name *folder* lists for the file that *name* opens there, else *name*.

    A first listing looks for *name* as spelled and reads no entry: a listed name is kept.
    Otherwise two more listings read entries with ``lstat`` and match them by device and inode
    (a listing's own inode numbers need not be the ones ``lstat`` gives on every filesystem).
    The first reads only the entries whose name, case-folded without dots and spaces, starts
    with the part of *name* before its ``~``; the second reads the rest. An entry that cannot
    be read is skipped. No listing is held: each entry is dropped once it is checked. A name
    that does not open, or a folder that cannot be listed, keeps the name as written.
    """
    stem = name.split("~")[0].casefold()
    try:
        wanted = os.lstat(os.path.join(folder, name))
        with os.scandir(folder) as listing:
            if any(entry.name == name for entry in listing):
                return name
        for likely in (True, False):
            with os.scandir(folder) as listing:
                for entry in listing:
                    folded = entry.name.casefold().replace(".", "").replace(" ", "")
                    if folded.startswith(stem) != likely:
                        continue
                    try:
                        found = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if (found.st_dev, found.st_ino) == (wanted.st_dev, wanted.st_ino):
                        return entry.name
    except OSError:
        pass
    return name


def _short_shaped(name: str) -> bool:
    """True when *name* has the shape Windows gives an 8.3 short name: a base of at most eight
    characters, at least one of them before a closing ``~`` and ASCII number, and at most one
    non-empty extension of at most three characters."""
    base, dot, ext = name.partition(".")
    if len(base) > 8 or len(ext) > 3 or "." in ext or (dot and not ext):
        return False
    head, tilde, number = base.rpartition("~")
    return bool(head and tilde and number.isascii() and number.isdigit())


def has_short_name(path: str) -> bool:
    """True when a name in *path* is shaped like a Windows 8.3 short name (:func:`_short_shaped`)."""
    return any(_short_shaped(name) for name in path.split(os.sep))


def long_name_spelling(path: str) -> str:
    """*path* with each name shaped like a Windows 8.3 short name spelled as its folder lists it.

    On WSL, DrvFs opens a short name such as ``AWS~1`` as the folder it lists as
    ``.aws``, and ``realpath`` keeps the short spelling, so one file has two absolute
    spellings. A name is short-shaped as :func:`_short_shaped` says; a name its
    folder lists as spelled, one that does not exist, and every other name are kept.
    """
    if not path.startswith(os.sep):
        return path
    out = ""
    for name in path.split(os.sep)[1:]:
        if _short_shaped(name):
            name = _listed_name(out or os.sep, name)
        out = f"{out}{os.sep}{name}"
    return out


def long_name_spellings(raw_path: bytes) -> list[bytes]:
    """:func:`realpath_spellings`, plus where it differs the :func:`long_name_spelling` of each
    one and of *raw_path* normalized, which still names the folder a link in it leaves. A path
    with no resolved spelling gets none."""
    out = realpath_spellings(raw_path)
    if not out:
        return out
    lexical = os.fsencode(os.path.normpath(os.fsdecode(raw_path)))
    for value in dict.fromkeys((*out, lexical)):
        spelled = os.fsencode(long_name_spelling(os.fsdecode(value)))
        if spelled != value and spelled not in out:
            out.append(spelled)
    return out


def _pack_strings(values: list[bytes]) -> bytes:
    body = [_LEN.pack(len(values))]
    for value in values:
        body.append(_LEN.pack(len(value)))
        body.append(value)
    return b"".join(body)


def _unpack_strings(payload: bytes) -> list[bytes]:
    """Inverse of :func:`_pack_strings`; ``ValueError`` on a truncated frame."""
    (count,) = _LEN.unpack_from(payload, 0)
    offset = _LEN.size
    out: list[bytes] = []
    for _ in range(count):
        (size,) = _LEN.unpack_from(payload, offset)
        offset += _LEN.size
        if len(payload) < offset + size:
            raise ValueError("truncated value")
        out.append(payload[offset : offset + size])
        offset += size
    return out


def _is_plain_drive_path(path: str) -> bool:
    """True for an absolute ``X:\\...`` path that ``ntpath`` would not rewrite.

    Anything else (relative, UNC or ``\\\\?\\``, a ``..`` or ``.`` name, a doubled or
    trailing separator, a forward slash) goes to ``os.path.realpath`` whole, so this
    file never spells what ``realpath`` normalizes.
    """
    drive, rest = os.path.splitdrive(path)
    return (
        bool(drive)
        and not drive.startswith("\\\\")
        and rest.startswith(os.sep)
        and os.path.normpath(path) == path
    )


def _realpath_memoizing_folders(path: str, folders: dict[str, str]) -> str:
    """``os.path.realpath(path)`` for a plain drive path, one call per existing folder.

    Where the separator is not ``/`` a prefix walk would drift from ``realpath``: on
    Windows it also returns the on-disk letter case and expands 8.3 short names, so a
    path with no link on the way does not resolve to itself. So this keeps
    ``realpath``'s own answers instead. *folders* maps a path to its answer for ONE
    batch. A path whose leaf exists goes to ``os.path.realpath`` whole, which is also
    what keeps a dangling link at the leaf on the standard library's route. A path
    whose leaf is missing is its parent's answer joined with the leaf as spelled,
    which is what non-strict ``realpath`` does with the part that does not exist.
    """
    known = folders.get(path)
    if known is not None:
        return known
    parent, leaf = os.path.split(path)
    try:
        os.lstat(path)
    except FileNotFoundError:
        if leaf and parent != path:
            answer = os.path.join(_realpath_memoizing_folders(parent, folders), leaf)
            folders[path] = answer
            return answer
    except (OSError, ValueError):
        pass
    answer = os.path.realpath(path)
    folders[path] = answer
    return answer


def _realpath_sharing_folders(
    path: str, plain: set[str], folders: dict[str, str], missing: set[str]
) -> str:
    """``os.path.realpath(path)``, reading each folder on the way once per *plain*.

    ``realpath`` walks a path from the root, one ``lstat`` per folder, so a batch of
    leaves under one home reads that home's folders again for every leaf. *plain*
    holds the prefixes this batch has read and found NOT to be links, and lives for
    ONE batch, so the next path reads only below the folders it shares.

    The answer is ``realpath``'s. A path with no link on the way resolves to itself:
    each prefix that is not a link is kept, and one that is missing or unreadable is
    kept as spelled, which is what non-strict ``realpath`` does one folder at a time.
    Nothing below a missing prefix exists, so no name below it is a link and none is
    read: *missing* holds the prefixes this batch found missing.
    The moment a prefix IS a link the WHOLE path goes to ``os.path.realpath``, so
    targets, chains, ``..`` inside a target and loops are resolved by the standard
    library with its own state, never composed here. A path this walk does not read
    plainly -- relative, a ``//`` root, an empty, ``.`` or ``..`` name -- goes to
    ``os.path.realpath`` whole too. Where the separator is not ``/`` the answers are
    memoized per folder in *folders* instead (:func:`_realpath_memoizing_folders`).
    """
    if os.sep != "/":
        if _is_plain_drive_path(path):
            return _realpath_memoizing_folders(path, folders)
        return os.path.realpath(path)
    if not path.startswith("/") or path.startswith("//"):
        return os.path.realpath(path)
    names = path.split(os.sep)[1:]
    if not all(name and name != "." and name != ".." for name in names):
        return os.path.realpath(path)
    prefix = ""
    for name in names:
        prefix = f"{prefix}{os.sep}{name}"
        if prefix in missing:
            return path
        if prefix in plain:
            continue
        try:
            is_link = os.lstat(prefix).st_mode & _S_IFMT == _S_IFLNK
        except FileNotFoundError:
            missing.add(prefix)
            return path
        except OSError:
            is_link = False
        if is_link:
            return os.path.realpath(path)
        plain.add(prefix)
    return path


def realpaths_sharing_folders(paths: list[str]) -> list[str | None]:
    """``os.path.realpath`` of every path, in order; ``None`` where it raised.

    One batch is one view of the folders the paths share: each is read once, where
    one ``realpath`` per path reads it once per path. Nothing is kept past the batch.
    """
    plain: set[str] = set()
    folders: dict[str, str] = {}
    missing: set[str] = set()
    out: list[str | None] = []
    for path in paths:
        try:
            out.append(_realpath_sharing_folders(path, plain, folders, missing))
        except (OSError, ValueError):
            out.append(None)
    return out


def realpath_many(raw_paths: list[bytes]) -> list[bytes]:
    """``os.path.realpath`` of every path, in order; ``b""`` where it raised.

    Mirrors ``security.paths._realpath_or_none`` (same swallowed exceptions) for
    the anchor rebuild, which asks about a few hundred paths per build: one frame each way
    instead of one round trip per anchor.  The empty answer is unambiguous because
    the parent absolutizes before sending, so a real answer is never empty.
    """
    plain: set[str] = set()
    folders: dict[str, str] = {}
    missing: set[str] = set()
    out: list[bytes] = []
    for raw in raw_paths:
        try:
            decoded = os.fsdecode(raw)
            out.append(os.fsencode(_realpath_sharing_folders(decoded, plain, folders, missing)))
        except (OSError, ValueError):
            out.append(b"")
    return out


def realpaths_of_files_in_folders(paths: list[str]) -> list[str | None]:
    """``os.path.realpath`` of each path, in order, where its folder exists as written and
    it names no folder; ``None`` otherwise, or where it raised.

    ``isdir`` walks the path as an ``open`` of it does, a ``..`` after a missing name
    included; ``realpath`` alone would fold that ``..`` onto whatever its text reaches.
    A missing leaf is still answered.
    """
    out: list[str | None] = []
    for path in paths:
        try:
            walked = os.path.isdir(os.path.dirname(path)) and not os.path.isdir(path)
            out.append(os.path.realpath(path) if walked else None)
        except (OSError, ValueError):
            out.append(None)
    return out


def non_folders(paths: list[str]) -> list[str | None]:
    """Each path whose name exists and does not lead to a folder; ``None`` for a folder,
    a missing name, or where the check raised."""
    out: list[str | None] = []
    for path in paths:
        try:
            os.lstat(path)
            out.append(None if os.path.isdir(path) else path)
        except (OSError, ValueError):
            out.append(None)
    return out


def _stat_or_none(path: str) -> os.stat_result | None:
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def same_folder(first: str, second: str) -> bool:
    """Whether two spellings that differ only in case or Unicode form name one folder on disk.

    When neither exists, the folders holding them decide: two distinct folders on a
    case-sensitive volume hold distinct names. Once both spellings meet in one parent
    the volume cannot be asked without writing to it, so they count as one (the callers
    then refuse); any other failure to look one up counts as one too. A spelling missing
    beside one that exists is looked up again, so a folder made between the two lookups
    is compared instead of read as another folder."""
    while True:
        try:
            one, other = _stat_or_none(first), _stat_or_none(second)
            if one is None and other is not None:
                one = _stat_or_none(first)
            elif other is None and one is not None:
                other = _stat_or_none(second)
        except (OSError, ValueError):
            return True
        if one is not None and other is not None:
            return os.path.samestat(one, other)
        if one is not None or other is not None:
            return False
        up_first, up_second = os.path.dirname(first), os.path.dirname(second)
        if up_first in (first, up_second) or up_second == second:
            return True
        first, second = up_first, up_second


def _handle(body: bytes) -> bytes:
    """One response body for one request body.

    Every failure becomes a STATUS_ERROR response carrying the exception's CLASS
    NAME and nothing else.  No message and no path: the request path is
    agent-supplied and the gateway's whole reason for resolving it is to keep it
    out of clear text, so it must not travel back in an error string either.

    That includes a body too short to hold a header, which is answered with request
    id 0.  The parent never issues 0, so it reads as "your frame was unreadable",
    fails closed, and discards this child -- which is right, because a parent that
    sent an unreadable header has lost protocol sync.  Parsing the header inside
    the try is what keeps a malformed frame from killing the child instead.
    """
    request_id = 0
    try:
        request_id, op = _REQ_HEADER.unpack_from(body, 0)
        payload = body[_REQ_HEADER.size :]
        if op == OP_REALPATH_SPELLINGS:
            answer = _pack_strings(realpath_spellings(payload))
        elif op == OP_REALPATH_MANY:
            answer = _pack_strings(realpath_many(_unpack_strings(payload)))
        elif op == OP_REALPATH_FILE_IN_FOLDER:
            paths = [os.fsdecode(raw) for raw in _unpack_strings(payload)]
            found = realpaths_of_files_in_folders(paths)
            answer = _pack_strings([os.fsencode(path) if path else b"" for path in found])
        elif op == OP_LONG_NAME_SPELLINGS:
            answer = _pack_strings(long_name_spellings(payload))
        elif op == OP_NON_FOLDERS:
            found = non_folders([os.fsdecode(raw) for raw in _unpack_strings(payload)])
            answer = _pack_strings([os.fsencode(path) if path else b"" for path in found])
        elif op == OP_SAME_FOLDER:
            first, second = (os.fsdecode(raw) for raw in _unpack_strings(payload))
            answer = b"1" if same_folder(first, second) else b"0"
        else:
            raise ValueError("unknown op")
    except BaseException as exc:  # noqa: BLE001 - a child that dies is a wedge
        name = type(exc).__name__.encode("ascii", "replace")
        return _LEN.pack(request_id)[:4] + bytes([STATUS_ERROR]) + name
    return _LEN.pack(request_id)[:4] + bytes([STATUS_OK]) + answer


def main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        header = _read_exactly(stdin, _LEN.size)
        if header is None:
            return 0
        (length,) = _LEN.unpack(header)
        body = _read_exactly(stdin, length)
        if body is None:
            return 0
        response = _handle(body)
        stdout.write(_LEN.pack(len(response)))
        stdout.write(response)
        stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
