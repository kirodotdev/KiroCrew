"""The record of which host hooks the user-hook merge copied into each spec Crew wrote.

A hook so copied keeps narrowing even after the host changes it (``spec_hooks.mark_host_imports``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path

from kiro_crew import agent as agent_mod

# Kept in the tree sealed agents cannot write. A key is kept as a digest: recognising an
# import needs equality, not the command text, which can hold a credential.
_HOST_IMPORTS_LEDGER = ".kirocrew-host-hooks"
_HOST_IMPORTS_MAX_BYTES = 8 * 1024 * 1024
#: :func:`recorded_host_imports` for a spec whose history is unknown (unlike no row).
UNKNOWN_IMPORTS: frozenset[str] = frozenset({"<unknown>"})


def _ledger_path() -> Path:
    from kiro_crew.config.paths import kiro_agents_dir

    return kiro_agents_dir() / _HOST_IMPORTS_LEDGER


def agents_dir_linked() -> bool:
    """Whether the ledger's writer would refuse the agents tree as reached through a link
    (``atomic_write.refuse_linked_parent``). Such a tree gets no record and widens nothing."""
    from kiro_crew.atomic_write import refuse_linked_parent

    try:
        refuse_linked_parent(_ledger_path())
    except OSError:
        return True
    return False


def key_digests(keys: "frozenset[tuple[str, str, str]]") -> frozenset[str]:
    """Each ``(event, command, matcher)`` key as the digest the ledger keeps."""
    return frozenset(hashlib.sha256(json.dumps(list(k)).encode()).hexdigest() for k in keys)


def spec_digests(hooks: object) -> frozenset[str] | None:
    """The digests of a spec's ``hooks`` in either shape, the object form or the array of
    documents; ``None`` when what each hook is cannot be told."""
    if not hooks:
        return frozenset()
    if isinstance(hooks, dict):
        return key_digests(agent_mod._hook_keys(hooks))
    if not isinstance(hooks, list):
        return None
    from kiro_crew.agent_sdk.spec_hooks import _OBJECT_EVENT_TO_HOOK_EVENT, spec_script_hooks

    keys = {v: k for k, v in _OBJECT_EVENT_TO_HOOK_EVENT.items()}
    try:
        read = spec_script_hooks("host_hook_seed", {"hooks": hooks})
    except Exception:  # noqa: BLE001 - a spec no reader can turn into hooks stays unknown
        return None
    as_object: dict = {}
    for h in read:
        entry = {"command": h.command, "matcher": h.matcher}
        as_object.setdefault(keys.get(h.event, h.event), []).append(entry)
    for doc in hooks:  # every one declared, past the run limit, turned off or unconfirmable
        action = doc.get("action") if isinstance(doc, dict) else None
        trigger = doc.get("trigger") if action else None
        canonical = (
            agent_mod._KAS_TRIGGER_CANONICAL.get(trigger.lower(), trigger)
            if isinstance(trigger, str)
            else None
        )
        event = agent_mod._event_for_hook_trigger(canonical)
        if isinstance(action, dict) and event:
            declared = {"command": action.get("command"), "matcher": doc.get("matcher")}
            as_object.setdefault(event, []).append(declared)
    return key_digests(agent_mod._hook_keys(as_object))


def hooks_digest(hooks: object) -> str:
    """One spec's ``hooks`` field as a digest, to tell the revision a pending row is for."""
    return hashlib.sha256(json.dumps(hooks, sort_keys=True, default=str).encode()).hexdigest()


# A spec's row: its imports' digests and the imports of a write not yet landed (that
# revision's hooks digest, its digests); ``None``: the history outgrew the bound.
_Row = tuple[frozenset[str], "tuple[str, frozenset[str]] | None"] | None
_Rows = dict[str, _Row]
# The rows, when each was written (by ``time.time``), the ledger's own ``ctime``, and the
# digests of the bytes Crew wrote to each spec from elsewhere (:func:`crew_written`).
_Ledger = tuple[_Rows, dict[str, float], float, dict[str, frozenset[str]]]
# The ledger key holding those digests; no spec file has an empty name.
_CREW_WRITTEN = ""
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _digests_in(v: object) -> frozenset[str]:
    if not isinstance(v, list) or not all(isinstance(d, str) and _DIGEST.fullmatch(d) for d in v):
        raise ValueError("not a list of digests")
    return frozenset(v)


def _row_in(v: object) -> tuple[_Row, float]:
    """A row as stored and when it was written; raises ``ValueError`` for any other shape."""
    if v is None:
        return None, 0.0
    if not isinstance(v, dict) or not {"keys", "pending"} <= v.keys():
        raise ValueError("not a host-hook row")
    pending, at = v["pending"], v.get("at", 0.0)  # a row from before rows had a time: never
    try:
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise ValueError("not a host-hook row")
    except OverflowError as exc:  # an int past a float's range
        raise ValueError("not a host-hook row") from exc
    if pending is not None:
        if not (isinstance(pending, list) and len(pending) == 2) or not (
            isinstance(pending[0], str) and _DIGEST.fullmatch(pending[0])
        ):
            raise ValueError("not a host-hook row")
        pending = (pending[0], _digests_in(pending[1]))
    return (_digests_in(v["keys"]), pending), float(at)


def _row_out(v: _Row, at: float) -> object:
    if v is None:
        return None
    pending = None if v[1] is None else [v[1][0], sorted(v[1][1])]
    return {"keys": sorted(v[0]), "pending": pending, "at": at}


#: How many times an entry replaced between ``lstat`` and ``open`` is looked at again.
_OPEN_ATTEMPTS = 3


def _open_entry(path: Path) -> int:
    """A read fd on the entry at *path* itself, never a link's target: the file opened must
    be the entry ``lstat`` found, as there is no ``O_NOFOLLOW`` on Windows. An entry another
    writer replaced in between is looked at again. Raises ``ValueError`` for a link or an
    entry that keeps changing, ``OSError`` when it cannot be opened."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for _attempt in range(_OPEN_ATTEMPTS):
        entry = os.lstat(path)
        reparse = (getattr(entry, "st_file_attributes", 0) or 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        )
        if stat.S_ISLNK(entry.st_mode) or reparse:
            raise ValueError(f"{path} is a link")
        try:
            fd = os.open(path, flags)  # a FIFO opens at once, then fails the caller's check
        except OSError as exc:
            if os.path.islink(path):
                raise ValueError(f"{path} is a link") from exc
            raise
        opened = os.fstat(fd)
        if opened.st_ino == entry.st_ino:
            return fd
        os.close(fd)
    raise ValueError(f"{path} changed as it was opened")


def _load_ledger(path: Path) -> _Ledger:
    """Each spec's row, when each was written, and when the ledger was; raises ``OSError``
    when it cannot be read now, and ``ValueError`` when what it holds is no ledger (a link,
    not a regular file, too big, a row of another shape)."""
    from kiro_crew.bounded_read import bounded_read_fd

    fd = _open_entry(path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path} is not a regular file")
        data = bounded_read_fd(fd, _HOST_IMPORTS_MAX_BYTES + 1)
        if len(data) > _HOST_IMPORTS_MAX_BYTES:
            raise ValueError(f"{path} is over its bound")
        doc = json.loads(data)
        if not isinstance(doc, dict):
            raise ValueError(f"{path} is not a host-hook record")
        held = doc.pop(_CREW_WRITTEN, {})
        if not isinstance(held, dict):
            raise ValueError(f"{path} is not a host-hook record")
        written = {k: _digests_in(v) for k, v in held.items()}
        rows: _Rows = {}
        stamps: dict[str, float] = {}
        for k, v in doc.items():
            rows[k], stamps[k] = _row_in(v)
        return rows, stamps, st.st_ctime, written
    finally:
        os.close(fd)


def _read_ledger(path: Path) -> _Rows | None:
    """Each spec's row; ``None`` when the ledger is absent, not a regular file, or unreadable."""
    try:
        return _load_ledger(path)[0]
    except (OSError, ValueError):
        return None


def _not_after(at: float, written: float) -> bool:
    """Whether a row stamped *at* can have been written by the write that left the ledger
    with ``ctime`` *written*: a coarse clock or a whole-second ``ctime`` lags the stamp by
    under a second."""
    return at < written + 1.0


def _vouched(at: float | None) -> bool:
    """Whether a row written at *at* was written since this process's seal began."""
    from kiro_crew import sandbox_wrap

    since = sandbox_wrap.sealed_since()
    return since is not None and at is not None and since < at


def _seed_rows(agents_dir: Path, *, every: bool = False) -> _Rows:
    """Every hook of each spec on disk, in either format and either hook shape, that holds
    the bundled hooks (one Crew wrote), or of every spec when *every* (a lost ledger's
    rows), under its name: what it copied in before is unknown, so all stay host hooks. A
    spec the spec reader refuses, or whose hooks cannot be told, is kept as ``None``, so
    its history stays unknown."""
    from kiro_crew.agent_sdk.spec_hooks import _OBJECT_EVENT_TO_HOOK_EVENT
    from kiro_crew.agent_spec_format import spec_suffix
    from kiro_crew.shell_audit_record import bundled_audit_hook_ids

    rows: _Rows = {}
    for entry in agents_dir.iterdir():
        if spec_suffix(entry) is None or entry.is_symlink() or not entry.is_file():
            continue
        try:
            hooks = _spec_hooks_at(entry)
        except (OSError, ValueError):
            rows[entry.name] = None
            continue
        if every or bundled_audit_hook_ids(entry.stem, hooks, _OBJECT_EVENT_TO_HOOK_EVENT):
            digests = spec_digests(hooks)
            rows[entry.name] = None if digests is None else (digests, None)
    return rows


def _spec_hooks_at(path: Path) -> object:
    """The ``hooks`` of the spec at *path*, read as the spec reader reads it; raises when
    it cannot be read."""
    from kiro_crew.agent_discovery import read_agent_spec_strict

    spec = read_agent_spec_strict(path, operation="host_hook_seed", source="unknown")
    return spec.get("hooks") if isinstance(spec, dict) else None


def _on_disk(path: Path) -> frozenset[str] | None:
    """The digests of the spec at *path* as it is now: none when it is absent, ``None``
    when it cannot be read."""
    if not os.path.lexists(path):
        return frozenset()
    try:
        hooks = _spec_hooks_at(path)
    except (OSError, ValueError):
        return None
    return spec_digests(hooks)


def _folded(row: _Row, on_disk: frozenset[str] | None) -> _Row:
    """*row* with a pending write an earlier writer left joined to it, as far as the spec
    on disk (*on_disk*) holds it, all of it when that spec cannot be read."""
    if row is None or row[1] is None:
        return row
    pending = row[1][1]
    return row[0] | (pending if on_disk is None else pending & on_disk), None


class RecordFilesBlocked(PermissionError):
    """This account may not open a record file that a spec write needs."""


def blocked_record_files() -> str | None:
    """Why this account may not open the ledger or its locks, with the command that
    repairs them (a run with ``sudo`` leaves them owned by root); ``None`` when it may."""
    if agents_dir_linked():
        return None  # no write records anything there
    path = _ledger_path()
    needs = {path: os.R_OK, _lock_path(".lock"): os.R_OK | os.W_OK}
    needs[_lock_path(".writer.lock")] = os.R_OK | os.W_OK
    # An entry that is a link is refused by its own check, and no command here follows one.
    blocked = [
        file
        for file, mode in needs.items()
        if os.path.lexists(file) and not file.is_symlink() and not os.access(file, mode)
    ]
    if not blocked:
        return None
    named = shlex.join(map(str, blocked))
    getuid = getattr(os, "getuid", None)
    if getuid is None:  # Windows
        return (
            f"this account cannot open these Kiro Crew files: {named}. Give it full control of them"
        )
    mine = [str(file) for file in blocked if os.lstat(file).st_uid == getuid()]
    others = [str(file) for file in blocked if str(file) not in mine]
    chown = [f"sudo chown {getuid()} {shlex.join(others)}"] if others else []
    chmod = [f"chmod u+rw {shlex.join(mine)}"] if mine else []
    repair = " && ".join(chown + chmod)
    return f"this account cannot open some of Kiro Crew's own files. Run `{repair}` in a terminal"


def _lock_path(suffix: str) -> Path:
    path = _ledger_path()
    return path.with_name(path.name + suffix)


def _open_lock(suffix: str) -> int:
    """A fd on the ledger's lock file *suffix*, made when absent."""
    from kiro_crew import platform_lock_compat as locks

    lock = _lock_path(suffix)
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        return locks.open_create_or_existing(lock, os.O_RDWR, 0o600)
    except PermissionError as exc:
        raise _with_repair(exc) from exc


def _with_repair(exc: PermissionError) -> PermissionError:
    """*exc* as :class:`RecordFilesBlocked` when a record file explains it."""
    why = blocked_record_files()
    return RecordFilesBlocked(why) if why else exc


@contextlib.contextmanager
def _writer_lock() -> Iterator[None]:
    """Held from staging a spec's pending row until it is settled, so one writer at a
    time stages, replaces and settles a spec."""
    from kiro_crew import platform_lock_compat as locks

    fd = _open_lock(".writer.lock")
    try:
        with locks.file_lock(fd, exclusive=True, wait=True):
            yield
    finally:
        os.close(fd)


def _update_row(
    spec: str,
    change: Callable[[_Row], _Row] | None,
    crew_change: Callable[[frozenset[str]], frozenset[str]] | None = None,
) -> None:
    """Replace spec *spec*'s row by *change* of it (with ``None``, replace the digests of
    what Crew wrote to the spec by *crew_change* of them instead, :func:`crew_written`),
    one writer at a time; raises when it may
    not have landed, the ledger left as it was. Only a ledger that is absent takes
    :func:`_seed_rows`. One that cannot be read now raises; one holding no ledger, which
    no reader can use either, is first copied aside, kept for the owner, and stays live
    (read as unknown) until the rebuilt one replaces it. Each row keeps when it was
    written, so rewriting the ledger vouches for no other spec's row; a row no write
    since the seal began vouches for first takes every hook its spec now holds."""
    from kiro_crew import platform_lock_compat as locks
    from kiro_crew.atomic_write import atomic_write

    path = _ledger_path()
    fd = _open_lock(".lock")
    try:
        with locks.file_lock(fd, exclusive=True, wait=True):
            now = time.time()
            lost = False
            try:
                ledger = _load_ledger(path) if os.path.lexists(path) else None
            except ValueError as exc:
                agent_mod.logger.warning("%s; copying it aside", exc)
                lost = True
                _copy_aside(path)
                ledger = None
            except PermissionError as exc:
                raise _with_repair(exc) from exc
            crew: dict[str, frozenset[str]] = {}
            if ledger is None:
                rows = _seed_rows(path.parent, every=lost)
                if change is None and not lost and rows.get(spec, ()) is None:
                    del rows[spec]  # unread as its own bytes are still to come, not unknown
                stamps = dict.fromkeys(rows, now)
            else:  # a row newer than the ledger holding it was not written by Crew
                rows, stamps, written, crew = ledger
                stamps = {k: at if _not_after(at, written) else 0.0 for k, at in stamps.items()}
            if change is None:  # Crew writes the spec itself: :func:`crew_written`
                digests = crew_change(crew.get(spec, frozenset())) if crew_change else frozenset()
                if digests:
                    crew[spec] = digests
                else:
                    crew.pop(spec, None)
            else:
                row = rows.get(spec, (frozenset(), None))
                if not _vouched(stamps.get(spec)):
                    held = _on_disk(path.parent / spec)
                    row = None if row is None or held is None else (row[0] | held, row[1])
                rows[spec], stamps[spec] = change(row), now
            body = _bounded_body(rows, stamps, spec, crew)
            atomic_write(path, body, restrict_to_owner=True)
    finally:
        os.close(fd)


def _aside_digest(path: Path) -> tuple[int, str]:
    """The size and SHA-256 of what a copy aside of the entry at *path* holds: nothing for a
    link or a file that is not regular."""
    digest, size = hashlib.sha256(), 0
    try:
        fd = _open_entry(path)
    except ValueError:
        return size, digest.hexdigest()
    with os.fdopen(fd, "rb") as source:
        if stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            for chunk in iter(lambda: source.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
    return size, digest.hexdigest()


def _kept_aside(path: Path) -> bool:
    """Whether a regular copy aside already holds exactly what the ledger at *path* holds,
    so a recovery that failed and is tried again keeps that copy."""
    held = _aside_digest(path)
    for kept in path.parent.glob(f"{path.name}.unreadable-*"):
        with contextlib.suppress(OSError, ValueError):
            if os.lstat(kept).st_size == held[0] and _aside_digest(kept) == held:
                return True
    return False


def _copy_aside(path: Path) -> None:
    """A whole copy of the ledger at *path* under a fresh name (so an earlier copy is never
    replaced), unless one holding the same bytes is kept already; a link, or a FIFO that
    would block, is copied as an empty file. Raises, with no copy left, when a regular
    ledger cannot be copied whole."""
    if _kept_aside(path):
        return
    kept, aside = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.unreadable-")
    try:
        with os.fdopen(kept, "wb") as out:
            try:
                src = _open_entry(path)
            except ValueError:  # a link: what it names is not copied
                return
            with os.fdopen(src, "rb") as source:
                if stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    shutil.copyfileobj(source, out)
                    out.flush()
                    if out.tell() != os.fstat(source.fileno()).st_size:
                        raise OSError(f"{path} was not copied whole")
    except BaseException:
        os.unlink(aside)
        raise


def record_host_imports(spec: str, keys: "frozenset[tuple[str, str, str]]") -> None:
    """Add *keys* to spec *spec*'s row (see :func:`_update_row`)."""
    _update_row(spec, lambda row: None if row is None else (row[0] | key_digests(keys), row[1]))


def _bounded_body(
    rows: _Rows, stamps: dict[str, float], spec: str, crew: dict[str, frozenset[str]]
) -> str:
    """*rows* and *crew* encoded within the read bound: a row that would pass it, *spec*'s
    first, then the largest, is kept as ``None`` for good, so that spec's hooks stay host hooks."""
    while True:
        doc = {k: _row_out(v, stamps.get(k, 0.0)) for k, v in sorted(rows.items())}
        held = {k: sorted(v) for k, v in sorted(crew.items())}
        body = json.dumps({**doc, _CREW_WRITTEN: held} if crew else doc)
        if len(body.encode("utf-8")) <= _HOST_IMPORTS_MAX_BYTES:
            return body
        kept = [k for k, v in rows.items() if v is not None]
        if not kept:
            raise ValueError("the host-hook record is over its bound")
        name = (
            spec
            if rows.get(spec) is not None
            else max(kept, key=lambda k: len((rows[k] or ((),))[0]))
        )
        agent_mod.logger.warning(
            "host-hook record for %s is over its bound; it stays unknown", name
        )
        rows[name] = None


# The spec a :func:`spec_imports` block will write, and the hooks its merge copied in.
_ARMED: ContextVar["tuple[Path, frozenset] | None"] = ContextVar("host_imports_armed", default=None)


@contextlib.contextmanager
def spec_imports(path: Path, config: dict) -> Iterator[None]:
    """Around Crew's write of the spec it built to *path*: let that write record, under the
    spec file's name, the host hooks the merge copied into it (:func:`admitted`). A spec
    no merge built gets no record, so its history stays unknown. *config* is the spec as
    built; the record is taken from what the write lands."""
    del config
    merged = agent_mod.host_imports_merged.get()
    agent_mod.host_imports_merged.set(None)  # one build, one spec: a second write has no record
    if (
        merged is None
        or path.parent.resolve() != _ledger_path().parent.resolve()
        or agents_dir_linked()
    ):
        yield
        return
    token = _ARMED.set((path.resolve(), merged))
    try:
        yield
    finally:
        _ARMED.reset(token)


def _file_digest(path: Path) -> str | None:
    """The SHA-256 of the entry at *path* itself, never a link's target; ``None`` when it is
    absent. Raises ``OSError`` or ``ValueError`` when it cannot be read as a regular file."""
    if not os.path.lexists(path):
        return None
    digest = hashlib.sha256()
    with os.fdopen(_open_entry(path), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError(f"{path} is not a regular file")
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _owner_saved(path: Path, crew: dict[str, frozenset[str]], since: float) -> bool:
    """Whether the spec at *path* was saved since the seal began (*since*) with bytes Crew
    did not write there from elsewhere (*crew*, :func:`crew_written`)."""
    try:
        st = os.lstat(path)
        fresh = not stat.S_ISLNK(st.st_mode) and st.st_ctime > since
        return fresh and _file_digest(path) not in crew.get(path.name, frozenset())
    except (OSError, ValueError):
        return False


def _recorded_since(path: Path, hooks: object) -> float | None:
    """When the seal began, for a write of *hooks* to *path* that is to be recorded; or None."""
    from kiro_crew import sandbox_wrap

    since = sandbox_wrap.sealed_since()
    if (
        not hooks
        or since is None
        or path.parent.resolve() != _ledger_path().parent.resolve()
        or agents_dir_linked()
    ):
        return None
    return since


def crew_write_on_record(path: Path, hooks: object, payload: bytes) -> bool:
    """Whether a spec at *path* that holds *payload* already may stay without a
    :func:`crew_written`: its hooks need no record, or these bytes are on record as Crew's."""
    if _recorded_since(path, hooks) is None:
        return True
    try:
        crew = _load_ledger(_ledger_path())[3]
    except (OSError, ValueError):
        return False
    return hashlib.sha256(payload).hexdigest() in crew.get(path.name, frozenset())


@contextlib.contextmanager
def crew_written(
    path: Path, hooks: object, *, payload: bytes, copied: bool = False
) -> Iterator[None]:
    """Around Crew's write of *payload*, a spec holding *hooks*, to *path* that no merge
    built: a copy of another spec's (*copied*: an app's, a fork's), or a rewrite of a spec
    the owner did not save since the seal began. While the file holds those bytes its hooks
    read as unknown history, so they only narrow, whatever its times say; a save that
    changes the file ends it. A write of no hooks is not recorded. A rewrite of the bytes
    already there is: replacing the file gives it a new change time, which alone would read
    as the owner's save. The digest is recorded before the write and the one it replaces is kept
    until the write lands; if the record cannot be written, this raises before the write,
    which then does not happen."""
    since = _recorded_since(path, hooks)
    if since is None:
        yield
        return
    try:
        crew = _load_ledger(_ledger_path())[3]
    except (OSError, ValueError):
        crew = {}
    if not copied and _owner_saved(path, crew, since):
        yield
        return
    digest = hashlib.sha256(payload).hexdigest()
    try:
        _update_row(path.name, None, lambda held: held | {digest})
    except ValueError as exc:  # over its bound: refused like a write that failed
        raise OSError(f"could not record Crew's write of {path.name}: {exc}") from exc
    yield

    def landed(held: frozenset[str]) -> frozenset[str]:
        try:
            return frozenset({digest}) if _file_digest(path) == digest else held | {digest}
        except (OSError, ValueError):
            return held | {digest}

    try:
        _update_row(path.name, None, landed)
    except Exception:  # noqa: BLE001 - the digests it replaces stay; each only narrows
        agent_mod.logger.warning("could not settle the record of Crew's write of %s", path.name)


def rewrite_spec(path: Path, hooks: object, *, payload: bytes, write: Callable[[], object]) -> None:
    """Crew's rewrite of the spec at *path* by *payload*, which *write* puts there: under
    :func:`crew_written`, or not at all when the file holds these bytes already. It then
    keeps its change time, so the owner's next save counts even with the same bytes."""
    from kiro_crew.unchanged_file import already_holds

    if already_holds(path, payload):
        return
    with crew_written(path, hooks, payload=payload):
        write()


def _still_crews(path: Path, held: frozenset[str], hooks: object) -> bool:
    """Whether the spec at *path* holds bytes Crew wrote from elsewhere (*held*), or, when
    *hooks* (as its reader read them) are given, may not be the file they were read from:
    the file changed while it was read here, or its hooks are not those."""
    try:
        before = _file_digest(path)
        if before is None or before in held:
            return before is not None
        if hooks is None:
            return False
        now = _spec_hooks_at(path)
        return _file_digest(path) != before or hooks_digest(now) != hooks_digest(hooks)
    except (OSError, ValueError):
        return True


@contextlib.contextmanager
def admitted(path: Path, data: dict) -> Iterator[None]:
    """Around the replacement of spec *path* by *data*, once its write is admitted: inside
    a :func:`spec_imports` block for *path*, record the copied hooks, none included, as
    pending for that revision, and once it lands keep them, with only keys the spec still
    holds. A refused write never gets here, so it leaves the record as it was. If the
    pending ones cannot be recorded, this raises before the replacement, which then does
    not happen. If a later step fails, the row keeps them pending: for the revision that
    landed they still count, and for any other the spec's history reads unknown. The next
    writer of that spec first joins them to its row, as far as the spec on disk holds
    them, and each writer clears only the pending row it staged."""
    armed = _ARMED.get()
    if armed is None or armed[0] != path.resolve():
        payload = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        from kiro_crew.unchanged_file import already_holds

        # ``_atomic_json_write`` leaves such a file alone, so its change time stays too.
        if already_holds(path, payload):
            yield
            return
        with crew_written(path, data.get("hooks"), payload=payload):
            yield
        return
    hooks = data.get("hooks")
    held = spec_digests(hooks)  # None: every copied hook is kept, as none can be ruled out
    added = key_digests(armed[1]) if held is None else key_digests(armed[1]) & held
    revision = hooks_digest(hooks)

    def write(change: Callable[[_Row], _Row]) -> None:
        try:
            _update_row(path.name, change)
        except Exception:  # noqa: BLE001 - the pending row stays, so nothing widens
            agent_mod.logger.warning("could not settle the host-hook record of %s", path.name)

    def own(row: _Row) -> bool:
        return row is not None and row[1] is not None and row[1][0] == revision

    with _writer_lock():
        on_disk = _on_disk(path)
        _update_row(
            path.name,
            lambda row: (
                None if row is None else ((_folded(row, on_disk) or row)[0], (revision, added))
            ),
        )

        def settle(row: _Row) -> _Row:
            if row is None:
                return None
            if not own(row):
                return row[0] | added, row[1]
            return ((row[0] | added) if held is None else (row[0] | added) & held), None

        try:
            yield
        except BaseException:
            landed = _landed(path, revision)  # None: unknown, so the pending row stays
            if landed:
                write(settle)
            elif landed is False:
                write(lambda row: None if row is None else (row[0], None if own(row) else row[1]))
            raise
        write(settle)


def _landed(path: Path, revision: str) -> bool | None:
    """Whether the spec at *path* is now the revision whose hooks digest is *revision*;
    ``None`` when that cannot be told."""
    if not os.path.lexists(path):
        return False
    try:
        return hooks_digest(_spec_hooks_at(path)) == revision
    except (OSError, ValueError):
        return None


def spec_row(spec_file: Path | None) -> str | None:
    """The row of the spec read from *spec_file*, as :func:`spec_imports` names it: the
    file's name with its suffix, not the name it declares. ``None`` outside the ledger's folder; raises
    when the folder cannot be resolved, as its history cannot be either."""
    if spec_file is None:
        return None
    here = spec_file.parent.resolve() == _ledger_path().parent.resolve()
    return spec_file.name if here else None


def recorded_host_imports(spec: str, hooks: object = None) -> frozenset[str] | None:
    """Spec *spec*'s recorded digests (with a pending write's, when *hooks* is that write's
    revision); :data:`UNKNOWN_IMPORTS` when its history outgrew the bound, a write left
    pending ones for another revision, the ledger cannot be read, its row was not
    written since the seal began (nor before the ledger was), or the file holds bytes Crew
    wrote there from elsewhere (:func:`crew_written`); ``None`` when no ledger holds a row
    for it. A rewrite for another spec vouches for no row but its own."""
    try:
        rows, stamps, written, crew = _load_ledger(_ledger_path())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return UNKNOWN_IMPORTS
    if spec in crew and _still_crews(_ledger_path().parent / spec, crew[spec], hooks):
        return UNKNOWN_IMPORTS
    if spec not in rows:  # a row by the stem alone is from before rows had a suffix
        return UNKNOWN_IMPORTS if Path(spec).stem in rows else None
    row = rows[spec]
    trusted = _vouched(stamps[spec]) and _not_after(stamps[spec], written)
    if not trusted or row is None or (row[1] is not None and row[1][0] != hooks_digest(hooks)):
        return UNKNOWN_IMPORTS
    return row[0] | (row[1][1] if row[1] is not None else frozenset())
