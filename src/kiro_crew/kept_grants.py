"""Grants kept across a gateway exit the user did not choose, and the user-stop mark.

A YOLO grant and a chat's Trust or Trust reads stay on across every exit the user
did not choose: any restart, an update's re-exec, a crash, a watchdog or OOM kill, a
host reboot, a stop the service manager sends on its own. Only a stop the user chose
ends them. This module is the store both kinds share:

* **The user-stop mark.** Every stop the user chooses (``kirocrew stop``,
  ``kirocrew service disable``, the desktop Quit, Ctrl+C on a foreground gateway,
  ``POST /api/shutdown`` with ``user_stop``)
  calls :func:`mark_user_stop` before the process goes. No other exit writes it.
* **The boot verdict.** :func:`boot_verdict` runs once per process image: with a mark
  present it deletes the mark and every record and answers ``"user_stop"``; without
  one it answers ``"kept"`` and the owners restore what their records hold.
* **The records.** One signed JSON file per kind (:data:`YOLO_RECORD`,
  :data:`CHATS_RECORD`), written by the owner that derives it from live state
  (``kept_yolo``, ``dashboard.chat_trust_restart``). :data:`WAKE_MARKS_RECORD` grants
  nothing: it says in which chats nobody else wrote. Nor does
  :data:`INTERRUPTED_WAKES_RECORD`: it names the chats a stop left a turn to, with the
  jobs that turn names (``dashboard.interrupted_job_turns``). A user stop leaves it,
  since the next start of another build wakes them as after any other stop. A user stop
  leaves :data:`CLOSED_CARDS_RECORD` too, which grants nothing either: it holds what agents
  are to hear about the approval cards a stop closed (``dashboard.approval_news``), as
  :data:`OPEN_CARDS_RECORD` does for the cards open now, which a crash would close.
  :data:`SESSION_YESES_RECORD` is written by a planned restart only, as one of its last
  steps (``dashboard.kept_session_yeses``), so any other exit leaves none. It also
  carries the restart card the restart ran for, with each asking chat's note for the
  turn after it, which grants nothing.

Everything lives in :data:`KEPT_GRANTS_LEAF` under the data home, a directory the
agent sandbox masks in every mode (``sandbox_leaves._CREW_HIDDEN_LEAVES``) and the
file tools refuse (``security.paths_lists``), so a sandboxed process can neither
write a record nor delete the mark. Each record also carries an HMAC-SHA256 keyed
from the dashboard token-signing key under a label of its own, so a record this
gateway did not write grants nothing: an unsigned, malformed, oversized or tampered
file is deleted, audited and read as absent. Nothing is written while that key is
the in-memory fallback, because no later boot could verify it.

The mark itself is unsigned on purpose: its only effect is to end grants.

A delete that ends a grant, a guarded write's rename and the mark are each made
durable by a sync of the directory before they are acknowledged, so a power loss
right after cannot bring back what the user ended; a turn-off whose sync the disk
refused says so instead. That sync runs off the event loop's thread (:func:`settle`);
only a Ctrl+C mark written when no thread can start syncs on it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, on_event_loop, replace_with_retry
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.config.loader import config_dir

logger = logging.getLogger(__name__)

#: The data-home directory holding the mark and the records. Masked by the sandbox.
KEPT_GRANTS_LEAF = "kept-grants"
#: Written by a stop the user chose; consumed by the next boot.
USER_STOP_FILE = "user-stop"
#: The YOLO grant that was live (``kept_yolo``).
YOLO_RECORD = "yolo.json"
#: The chats that held Trust or Trust reads (``dashboard.chat_trust_restart``).
CHATS_RECORD = "chats.json"
#: Per-chat YOLO and whether Settings offers it (``dashboard.chat_yolo``).
CHAT_YOLO_RECORD = "chat_yolo.json"
#: An old YOLO's move to Trust on all chats (``dashboard.yolo_migration``).
MIGRATION_RECORD = "yolo_migration.json"
#: The chats nobody but their owner and creator wrote in (``dashboard.kept_wake_marks``).
WAKE_MARKS_RECORD = "wake_marks.json"
#: The idle chats a stop cut background jobs in, to wake at the next start
#: (``dashboard.interrupted_job_turns``).
INTERRUPTED_WAKES_RECORD = "interrupted_wakes.json"
#: What agents are still to hear about the approval cards a stop closed
#: (``dashboard.approval_news``).
CLOSED_CARDS_RECORD = "closed_cards.json"
#: The same for the cards open and the background jobs running now, for a start after a crash
#: (``dashboard.approval_news``, ``dashboard.crash_jobs``).
OPEN_CARDS_RECORD = "open_cards.json"
#: Trust's once-a-session answers and a mode's AWS confirms, kept by a planned restart
#: alone, with the restart card it ran for (``dashboard.kept_session_yeses``).
SESSION_YESES_RECORD = "session_yeses.json"

#: Boot verdicts.
VERDICT_USER_STOP = "user_stop"
VERDICT_KEPT = "kept"

_ENVELOPE_VERSION = 1
#: A record names a handful of chats or one grant; the bound keeps a file this module
#: did not write from making the boot read unbounded.
_MAX_RECORD_BYTES = 256 * 1024
#: Domain label for the record MAC, so no other signature made with the token-signing
#: key can be replayed as a record.
_MAC_LABEL = b"kirocrew/kept-grants/v1"
_MAC_HEX_LEN = 64
#: Tries and the pause between them for a record rename or unlink that Windows refuses
#: while another process (a scanner, an indexer) holds the file open for a moment:
#: ``atomic_write.replace_with_retry``'s count and backoff, about 0.45 s in all.
_HELD_TRIES = 10
_HELD_PAUSE_S = 0.05

_verdict_lock = threading.Lock()
_verdict: str | None = None
#: The records a user stop cleared at this boot, by name, for their owners' audits.
_cleared: dict[str, dict[str, Any] | None] = {}
#: The user-stop mark as this boot read it; ``""``: there was none, or it could not be read.
_stop_mark = ""


def kept_dir(home: Path | None = None) -> Path:
    """The directory under the data home (*home*, else the current one) for the mark and records."""
    return (config_dir() if home is None else home) / KEPT_GRANTS_LEAF


def _audit(operation: str, outcome: str, resources: str) -> None:
    """One SEL event. Never raises: an audit failure must not keep a grant."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="kept_grants",
            operation=operation,
            outcome=outcome,
            source="kept_grants",
            resources=resources,
        )
    except Exception:
        logger.warning("SEL audit failed for %s/%s", operation, outcome, exc_info=True)


def _ensure_dir(home: Path | None = None) -> Path | None:
    """The record directory, created owner-only. ``None`` when it is not a real directory.

    A link at the name is refused rather than followed, so nothing written here can
    land somewhere a sandboxed process could reach.
    """
    path = kept_dir(home)
    try:
        if path.is_symlink():
            logger.warning("kept grants: %s is a link; nothing is kept", path)
            return None
        # Never the parents: a data home that is gone (a removed home, a write landing
        # after its owner went away) must not be recreated just to hold a record.
        path.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            logger.warning("kept grants: %s is not a directory; nothing is kept", path)
            return None
        try:
            # Owner-only even if it already existed: the records are signed grants.
            platform_compat.restrict_dir_to_owner(path)
        except OSError:
            pass
        return path
    except OSError:
        logger.warning("kept grants: could not prepare %s", path, exc_info=True)
        return None


def _read_bounded(path: Path) -> str | None:
    """The file's text, or ``None`` when there is no regular file under the bound.

    Opened by descriptor, non-blocking and without following a link, so a FIFO or a
    link planted at the name can neither hang the boot read nor redirect it. Windows
    has neither flag, so a link is refused there by the ``is_symlink`` check first.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        if path.is_symlink():
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RECORD_BYTES:
            return None
        return bounded_read_fd(fd, _MAX_RECORD_BYTES + 1).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _mac_key() -> bytes | None:
    """The record MAC key, or ``None`` when the token-signing key is not persisted."""
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        secret = get_persisted_secret()
    except Exception:
        logger.debug("kept grants: no persisted signing key", exc_info=True)
        return None
    return hmac.new(secret, _MAC_LABEL, hashlib.sha256).digest()


def _signed_text(kind: str, body: dict[str, Any]) -> str:
    return json.dumps(
        {"version": _ENVELOPE_VERSION, "kind": kind, "body": body},
        sort_keys=True,
        separators=(",", ":"),
    )


def _mac(key: bytes, kind: str, body: dict[str, Any]) -> str:
    return hmac.new(key, _signed_text(kind, body).encode("utf-8"), hashlib.sha256).hexdigest()


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("kept grants: could not remove %s", path, exc_info=True)


def _sync_dir(directory: Path, *, best_effort: bool = True) -> None:
    """Sync *directory*'s entries, so its last deletes and renames survive a power loss.

    By default a failed sync is logged, not raised: the change it makes durable has
    already happened. ``best_effort=False`` raises it, for a caller that reports it.
    Blocks for as long as the disk takes: call it off the event loop's thread and
    outside any lock the loop takes.
    """
    try:
        present = directory.is_dir()
    except OSError:
        if not best_effort:
            raise
        logger.warning("kept grants: could not look up %s to sync it", directory, exc_info=True)
        return
    if present:
        fsync_dir(directory, best_effort=best_effort)


#: What a turn-off's answer adds when :func:`settle` returns False.
NOT_SAVED = "The disk did not confirm this change was saved, so a power loss could undo it."


async def settle() -> bool:
    """Return once every delete and rename already made in the record directory is durable.

    The sync runs on a worker thread. Every path that acknowledges a user's turn-off
    awaits it after the change and before its answer, never inside the change itself,
    so the grant is already off in memory while the disk catches up. True: durable, or
    a platform or filesystem that cannot sync a directory. False: the disk refused the
    sync; the grant is still off in memory, and the caller says so instead of
    confirming the change for good. Never raises.
    """
    try:
        await asyncio.to_thread(_sync_dir, kept_dir(), best_effort=False)
    except Exception:
        logger.warning("kept grants: could not sync the record directory", exc_info=True)
        return False
    return True


def _envelope_text(key: bytes, kind: str, body: dict[str, Any]) -> str:
    envelope = {
        "version": _ENVELOPE_VERSION,
        "kind": kind,
        "body": body,
        "mac": _mac(key, kind, body),
    }
    return json.dumps(envelope, sort_keys=True)


def write_record(name: str, kind: str, body: dict[str, Any], *, home: Path | None = None) -> bool:
    """Sign and write the *kind* record *name* as it is. Returns whether it was written.

    For a record nothing in memory waits on; a change a reader sees goes through
    :func:`commit_then_publish`. *home* pins the data home for a write that runs on
    another thread later than the change it records. Without a persisted signing key
    the record is removed instead, so a later boot finds nothing rather than a record
    it cannot verify. Never raises.
    """
    try:
        key = _mac_key()
        directory = _ensure_dir(home)
        if directory is None:
            return False
        path = directory / name
        if key is None:
            _remove(path)
            return False
        atomic_write(path, _envelope_text(key, kind, body), mode=0o600)
        return True
    except Exception:
        logger.warning("kept grants: could not write %s", name, exc_info=True)
        return False


#: :func:`commit_then_publish`'s answers besides True and False.
STALE = None


def commit_then_publish(
    name: str,
    kind: str,
    body: Callable[[], dict[str, Any] | None],
    *,
    lock: AbstractContextManager[Any],
    still: Callable[[], bool],
    publish: Callable[[], None] | None = None,
    on_rename: Callable[[], None] | None = None,
    home: Path | None = None,
) -> bool | None:
    """Put a change's record on disk, durably, and only then publish the change.

    The one path every owner of a kept record writes through. *body* is read under
    *lock* (``None`` removes the record). The signed file is written and synced under
    a temporary name, renamed over the record under *lock* while *still* holds, and
    the directory is synced (strict); only then, under *lock* and while *still*
    holds, does *publish* run. *on_rename* runs under *lock* with the rename or
    unlink itself, for an owner's own note of what the file holds (never a change a
    reader acts on). *lock* is held for a look at memory, one rename or unlink and
    *publish*, never across a write or a sync. On Windows, off the event loop, a rename
    or unlink that another process's open handle refuses is tried again up to
    :data:`_HELD_TRIES` times: each try checks *still* first under *lock*, and the
    pause between two tries is spent with *lock* let go.

    Answers True once the record is durable and *publish* ran; False when the change
    cannot be kept (no data home, no persisted signing key, a write or a sync the disk
    refused), with nothing published, so the caller refuses a widening change with
    a retryable error; :data:`STALE` when *still* stopped holding, with nothing
    published, so the caller reads again. A record renamed in place whose directory
    sync then fails is removed (fewer grants after a restart, never one that was
    refused), unless a later change has put its own file in place since; one found
    stale after the sync is left for the change that made it stale, whose owner
    writes after this one under the same writer lock. Without a key a record that would
    be written is removed, so no later boot finds one it cannot verify. Never raises.
    """
    try:
        directory = _ensure_dir(home)
        if directory is None:
            return False
        path = directory / name
        with lock:
            if not still():
                return STALE
            payload = body()
        tmp: Path | None = None
        placed: tuple[int, int, int] | None = None
        if payload is not None:
            key = _mac_key()
            if key is None:
                _remove(path)
                return False
            tmp = _synced_tmp(path, _envelope_text(key, kind, payload))
        # One try on POSIX (which renames and unlinks an open file) and on
        # the event loop (which must not sleep).
        tries = _HELD_TRIES if platform_compat.IS_WINDOWS and not on_event_loop() else 1
        while True:
            with lock:
                if not still():
                    if tmp is not None:
                        _remove(tmp)
                    return STALE
                try:
                    if tmp is not None:
                        os.replace(tmp, path)
                        placed = _file_id(path)
                    else:
                        path.unlink(missing_ok=True)
                except PermissionError:
                    tries -= 1
                    if tries <= 0:
                        raise
                else:
                    if on_rename is not None:
                        on_rename()
                    break
            # Slept with *lock* let go: a reader of memory never waits behind it.
            time.sleep(_HELD_PAUSE_S)
        try:
            _sync_dir(directory, best_effort=False)
        except Exception:
            # The record is in place but not durable, and the change it holds is
            # refused: drop it, so no boot restores what was never published. Only
            # the file this call renamed: a later change may have put its own there.
            with lock:
                if placed is not None and _file_id(path) == placed:
                    _remove(path)
            raise
        with lock:
            if not still():
                return STALE
            if publish is not None:
                publish()
        return True
    except Exception:
        logger.warning("kept grants: could not commit %s", name, exc_info=True)
        return False


def _file_id(path: Path) -> tuple[int, int, int] | None:
    """Which file *path* names now (device, inode, change time); ``None`` for none."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_ctime_ns


def _synced_tmp(path: Path, text: str) -> Path:
    """Write *text* beside *path* under a temporary name, synced. Returns that name."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    _remove(tmp)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        view = memoryview(text.encode("utf-8"))
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    return tmp


def remove_record(name: str, *, home: Path | None = None) -> bool:
    """Delete record *name* under *home* (else the current data home), if any.

    Returns whether no record is left: a refused unlink is logged and returns False,
    so a caller that acknowledges the change can say it may not be saved. Never raises.
    """
    try:
        path = kept_dir(home) / name
        if path.is_symlink() or path.exists():
            _remove(path)
        return not (path.is_symlink() or path.exists())
    except Exception:
        logger.warning("kept grants: could not remove %s", name, exc_info=True)
        return False


def void_record(name: str) -> bool:
    """End record *name* for good: emptied where it lies and synced, then deleted.

    Returns whether the delete is durable. One the disk refuses still leaves nothing a
    later boot reads as kept, since an emptied file carries no signature. Blocks on the
    disk: call it off the event loop's thread. A refusal is logged, never raised.
    """
    path = kept_dir() / name
    flags = os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        if path.exists() and not path.is_symlink():
            fd = os.open(path, flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except OSError:
        logger.warning("kept grants: could not empty %s", name, exc_info=True)
    try:
        path.unlink(missing_ok=True)
        _sync_dir(path.parent, best_effort=False)
        return True
    except OSError:
        logger.warning("kept grants: could not delete %s", name, exc_info=True)
        return False


def _reject(path: Path, name: str, reason: str) -> None:
    logger.warning("kept grants: discarding %s (%s)", name, reason)
    _audit("kept_grants:record_rejected", "denied", f"record:{name}, reason:{reason}")
    _remove(path)


def read_record(name: str, kind: str) -> dict[str, Any] | None:
    """The verified body of the *kind* record *name*, or ``None``.

    Fails closed: a link, a non-regular file, an oversized, unparseable or
    wrong-kind document, a missing or wrong MAC, or no persisted key to check it
    with all read as no record, and a present-but-rejected file is deleted and
    audited. Never raises.
    """
    try:
        path = kept_dir() / name
        if not (path.is_symlink() or path.exists()):
            return None
        text = _read_bounded(path)
        if text is None:
            _reject(path, name, "not_a_regular_file")
            return None
        try:
            envelope = json.loads(text)
        except ValueError:
            _reject(path, name, "unparseable")
            return None
        if not isinstance(envelope, dict) or envelope.get("version") != _ENVELOPE_VERSION:
            _reject(path, name, "wrong_version")
            return None
        body, mac = envelope.get("body"), envelope.get("mac")
        if envelope.get("kind") != kind or not isinstance(body, dict):
            _reject(path, name, "wrong_kind")
            return None
        if not isinstance(mac, str) or len(mac) != _MAC_HEX_LEN or not mac.isascii():
            _reject(path, name, "unsigned")
            return None
        key = _mac_key()
        if key is None:
            _reject(path, name, "no_signing_key")
            return None
        if not hmac.compare_digest(mac, _mac(key, kind, body)):
            _reject(path, name, "bad_signature")
            return None
        return body
    except Exception:
        logger.warning("kept grants: could not read %s", name, exc_info=True)
        return None


def mark_user_stop(via: str) -> bool:
    """Record that the user chose to stop Kiro Crew, before the process goes.

    *via* names the path for the audit (``cli``, ``desktop``, ``ctrl_c``, ...).
    Returns whether the mark is on disk. Never raises: a stop must go ahead even when
    the mark cannot be written, and the grants are then kept as for any other exit.
    """
    try:
        directory = _ensure_dir()
        if directory is None:
            return False
        payload = json.dumps({"version": 1, "via": str(via)[:32], "at": time.time()})
        # Durable before the stop goes ahead, so a power loss right after it still
        # ends the grants.
        atomic_write(directory / USER_STOP_FILE, payload, mode=0o600, fsync=True)
        _sync_dir(directory)
    except Exception:
        logger.warning("kept grants: could not write the user-stop mark", exc_info=True)
        return False
    _audit("kept_grants:user_stop", "recorded", f"via:{str(via)[:32]}")
    return True


def mark_app_quit() -> str:
    """The desktop app's Quit reached this gateway: the mark that the app left for it, ``""`` for
    none. One is written here then, and another stop's stays."""
    text = _read_bounded(kept_dir() / USER_STOP_FILE)
    if text and _mark_via(text) == "desktop":
        _audit("kept_grants:user_stop", "recorded", "via:desktop")
        return text
    if text is None:
        mark_user_stop("desktop")
    return ""


def withdraw_user_stop() -> None:
    """Remove a mark whose stop stopped nothing (the CLI found no gateway to stop)."""
    try:
        _remove(kept_dir() / USER_STOP_FILE)
    except Exception:
        logger.debug("kept grants: could not withdraw the user-stop mark", exc_info=True)


def port_in_this_home(port: int) -> bool:
    """Whether the gateway on *port* uses this data home, so a stop's mark reaches it.

    Proven live, never from a file alone: the pid this data home's ``run/`` records
    for *port* must itself hold the port's listener and be this user's gateway
    (``port_resolution._gateway_owns_port``). A credential a crashed gateway left
    behind proves nothing. Never raises; anything unproven counts as another home.
    """
    try:
        from kiro_crew.port_resolution import _gateway_owns_port

        return bool(_gateway_owns_port(int(port)))
    except Exception:
        return False


def port_is_the_service(port: int) -> bool:
    """Whether the gateway this home records for *port* is the one the service runs.

    :func:`port_in_this_home` proves the mark reaches a gateway of this home; this
    adds that the service ``disable`` stops is that same process (or its launcher),
    so a foreground gateway of this home cannot stand in for a service on another
    data home. Never raises; anything unproven is False.
    """
    try:
        from kiro_crew.instances import run_marker
        from kiro_crew.service import gateway_identity

        pid = run_marker.read_pid(int(port))
        return pid is not None and gateway_identity.service_runs_pid(pid)
    except Exception:
        return False


def run_user_stop(stop: Callable[[], None], *, via: str) -> None:
    """Run *stop*, a stop the user asked for, with the user-stop mark written first.

    The mark goes down before anything is signalled, so a gateway that exits at once
    still finds it at its next boot. A stop that exits non-zero stopped nothing
    (no gateway, a refusal, a denied signal), so its mark is taken back and the next
    boot keeps the grants as after any other exit.
    """
    # A mark already down is an earlier stop's, still unread by a boot: a repeat stop
    # that finds nothing to stop must leave it.
    earlier = (kept_dir() / USER_STOP_FILE).exists()
    marked = mark_user_stop(via)
    try:
        stop()
    except SystemExit as exc:
        if marked and not earlier and exc.code not in (0, None):
            withdraw_user_stop()
        raise


def _mark_via(text: str | None) -> str:
    if text is None:
        return "unknown"
    try:
        data = json.loads(text)
    except ValueError:
        return "unknown"
    via = data.get("via") if isinstance(data, dict) else None
    return via[:32] if isinstance(via, str) and via.isascii() else "unknown"


def _aside(mark: Path) -> Path:
    return mark.with_name(f"{USER_STOP_FILE}.read")


def _remove_read(mark: Path, text: str | None) -> None:
    """Delete the *mark* this boot read as *text*, and not one that a stop made since then has
    put there for the next boot. Moved first, so what is looked at is what goes."""
    moved = _aside(mark)
    try:
        replace_with_retry(mark, moved)
        if _read_bounded(moved) != text and not os.path.lexists(mark):
            replace_with_retry(moved, mark)
            return
    except OSError:
        logger.warning("kept grants: could not remove %s", mark, exc_info=True)
        return
    _remove(moved)


def boot_verdict() -> str:
    """Whether this boot follows a stop the user chose. Decided once per process image.

    The first call consumes the mark: with one present it deletes every kept record
    (an old YOLO's pending move to Trust included), then the mark unless the disk
    kept a record, audits the clear and answers :data:`VERDICT_USER_STOP`, so nothing
    is restored. Otherwise it answers :data:`VERDICT_KEPT`. An exec starts a new image,
    so an in-place restart decides again. Never raises; a mark that cannot be read is
    still a user stop.
    """
    global _verdict, _stop_mark
    with _verdict_lock:
        if _verdict is not None:
            return _verdict
        verdict = VERDICT_KEPT
        try:
            mark = kept_dir() / USER_STOP_FILE
            if not os.path.lexists(mark):
                mark = _aside(mark)  # an earlier boot could not finish with it
            if mark.is_symlink() or mark.exists():
                text = _read_bounded(mark)
                via = _mark_via(text)
                _stop_mark = text or ""
                verdict = VERDICT_USER_STOP
                left = False
                # Read before the delete, so each owner can audit what the stop
                # ended (:func:`cleared_record`); deleted here, so a boot whose owner
                # never runs still leaves nothing for a later boot to restore.
                for name, kind in (
                    (YOLO_RECORD, "yolo"),
                    (CHATS_RECORD, "chats"),
                    (CHAT_YOLO_RECORD, "chat_yolo"),
                    (MIGRATION_RECORD, "yolo_migration"),
                    (WAKE_MARKS_RECORD, "wake_marks"),
                    (SESSION_YESES_RECORD, "session_yeses"),
                ):
                    _cleared[name] = read_record(name, kind)
                    if not remove_record(name):
                        left = True
                # A record the disk kept keeps the mark too, so a later boot is still
                # one after this stop and restores nothing.
                if not left:
                    _remove_read(mark, text)
                _audit("kept_grants:cleared", "disabled", f"reason:user_stop, via:{via}")
        except Exception:
            logger.warning("kept grants: could not read the user-stop mark", exc_info=True)
        _verdict = verdict
        return verdict


def cleared_record(name: str) -> dict[str, Any] | None:
    """The verified body a user stop cleared from record *name* at this boot, if any."""
    with _verdict_lock:
        return _cleared.get(name)


def stop_mark() -> str:
    """The mark of the stop the user chose before this boot; ``""`` when there is none to read."""
    with _verdict_lock:
        return _stop_mark


def _reset_for_tests() -> None:
    """Forget the boot verdict, so the next call decides again."""
    global _verdict, _stop_mark
    with _verdict_lock:
        _verdict = None
        _stop_mark = ""
        _cleared.clear()
