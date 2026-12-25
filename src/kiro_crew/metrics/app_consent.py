"""The consent epoch the app-event drain (:mod:`kiro_crew.metrics.app_events`) counts under.

An app stamps each event it queues with the epoch it read from its consent file. An
epoch is a random token issued for one consent snapshot: recording on, export
permitted, personal apps named by id. Anything that may have moved the snapshot makes
the epoch stale: a config write the watcher applies (:func:`note_config_write`), a
withdrawal or opt-in the consent worker applies, an install whose snapshot differs
(:func:`note_built`). At its next pass the drain issues a new epoch for the snapshot of
the live recorder (:func:`refresh`) and counts only events of the current epoch, so an
event written under a consent that has since changed, however briefly, is never counted.

**Persisted.** The epoch, its snapshot, the stale mark and the config write time it
vouches for are kept in :data:`EPOCH_FILE` in the data home, written before an app is
told the epoch and before anything is counted under it; so are each app's name moves
(:func:`written_moves`). A drain pass that finds the
epoch good vouches for it: the file says fresh, with the config files' write time once
that write is :data:`CONFIG_SETTLED_SECS` old (the watcher and the consent worker have
applied it by then). Until a pass of this process vouched, the file says stale. A
restart keeps the epoch when the file says fresh, its config time is the config files'
time now, and the first recorder's snapshot is the one it was issued for, so events
queued under it still count once. Otherwise it starts a new epoch: after a change marked
before the restart, a config write made while no gateway ran, or a run that stopped
before its first pass (one an environment pin turned recording off for, say). The
watcher and the consent worker write the mark from their own threads right after a
change (:func:`persist`), never on the event loop; the drain writes it at its start. Only
the process that runs the drain writes the file.

**One lock.** The drain checks the epoch and records under :data:`_lock`
(:func:`held`); the provider takes it to install or detach a recorder, so a withdrawal
cannot land between the drain's check and its counter write.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import secrets
import threading
import time
from typing import Callable, Iterable, Iterator, Optional

from kiro_crew.metrics import known_read

logger = logging.getLogger(__name__)

#: The file in the data home that keeps the epoch across restarts.
EPOCH_FILE = "app_telemetry_epoch.json"

#: Recording on; where export goes (``"<level>:<destinations>"``: :data:`EXPORT_NONE`,
#: :data:`EXPORT_BUILTIN` or :data:`EXPORT_OPTED_IN`, then a fingerprint of the destinations
#: the points reach); personal apps named by id.
Snapshot = tuple[bool, str, bool]

#: Nothing leaves the machine.
EXPORT_NONE = 0
#: Only the built-in Kiro destination receives points (recording on, no explicit opt-in).
EXPORT_BUILTIN = 1
#: The configured destinations receive points too (an explicit opt-in).
EXPORT_OPTED_IN = 2

#: A config write this old was applied: the watcher polls every 2 s, the consent worker
#: rechecks every 30 s. A restart within it of a write starts a new epoch.
CONFIG_SETTLED_SECS = 120.0

#: The provider holds its own lock first, then this one; the drain only this one.
_lock = threading.Lock()
#: Serialises writes of :data:`EPOCH_FILE`, so an older state never lands after a newer.
_write_lock = threading.Lock()
#: The current epoch and the snapshot it was issued for; ``None`` until loaded.
_epoch: Optional[str] = None  # process-cache-ok: reset per test (conftest)
_snapshot: Optional[Snapshot] = None  # process-cache-ok: reset per test (conftest)
#: The snapshot of the installed recorder; ``None`` while none is (detached, rebuilding).
_live: Optional[Snapshot] = None
#: The snapshot of the last recorder installed, kept across a detach, so a rebuild after a
#: config write can tell whether consent moved.
_last: Optional[Snapshot] = None  # process-cache-ok: reset per test (conftest)
#: Something may have moved the snapshot since the epoch was issued.
_stale = False
#: A pass of this process found the epoch good; until then the file says stale.
_vouched = False
#: This process runs the drain, so it is the one that writes :data:`EPOCH_FILE`.
_owner = False
#: The config files' write time (ns) the epoch vouches for: every config write up to it was
#: applied while it was current.
_config_at: Optional[str] = None  # process-cache-ok: reset per test (conftest)
#: What :data:`EPOCH_FILE` last received from this process.
#: How often each app's exported name moved under the current epoch (``app_events``
#: binds an app's lines to its name and this count): only a moved app's queued lines stop
#: counting. Kept in :data:`EPOCH_FILE` beside the epoch, emptied with each new one.
_moves: dict[str, int] = {}  # process-cache-ok: reset per test (conftest)
#: Each app's last known exported name, as a digest, so a move is seen across a restart.
_named: dict[str, str] = {}  # process-cache-ok: reset per test (conftest)
_Written = tuple[Optional[str], Optional[Snapshot], bool, Optional[str], tuple]
_written: Optional[_Written] = None  # process-cache-ok: reset per test (conftest)
#: Moves at every install and detach, so a pass can tell its recorder is still the live one.
_generation = 0
#: Whether a failed write of :data:`EPOCH_FILE` was already warned about (once per streak).
_warned = False
_UNSET = object()


def _new_epoch() -> str:
    return secrets.token_hex(8)


def note_built(
    consent: Optional[bool],
    outbound: object = _UNSET,
    personal: object = _UNSET,
    *,
    export_moved: bool = False,
    exports: Optional[str] = "",
) -> None:
    """A recorder was installed with *consent*, *outbound* (``outbound_consented``, ``None``
    with no destination), *personal* (``personal_ids``) and *exports* (a fingerprint of the
    destinations that receive its points, the built-in one included; ``""`` for none, see
    ``recorder_build.export_key``; ``None`` when the build never read them, as one without
    the metrics SDK: unknown, so nothing counts and the epoch is kept). Called under the
    provider's lock.
    With *outbound* unset it is the consent worker's placeholder before a rebuild: an off
    recorder for a withdrawal, nothing live yet otherwise. That makes the epoch stale when
    recording or where export goes moved against the last recorder installed (a rebuild
    for a harness keeps it; one for moved endpoints passes *export_moved*)."""
    global _live, _last, _stale, _generation
    with _lock:
        _generation += 1
        if outbound is _UNSET:
            _live = (False, f"{EXPORT_NONE}:", False) if consent is False else None
            if export_moved or _last is None or _last[0] != (consent is True):
                _stale = True
            if consent is False:
                _last = _live
            return
        if consent is None or (consent is True and exports is None):
            _live = None  # consent or export unknown: nothing counts, nothing goes or moves
            return
        exports = exports or ""
        level = EXPORT_OPTED_IN if outbound is True else EXPORT_BUILTIN if exports else EXPORT_NONE
        _live = _last = (consent is True, f"{level}:{exports if level else ''}", personal is True)
        if _snapshot is not None and _live != _snapshot:
            _stale = True


def note_detached() -> None:
    """The live recorder was dropped (a config write, a rebuild, a shutdown). Called under
    the provider's lock; waits for a drain still recording under the epoch."""
    global _live, _generation
    with _lock:
        _generation += 1
        _live = None


#: Every config input of the snapshot lives under ``telemetry`` (``enabled``, the export
#: destinations, ``personal_app_ids``; the environment pins are no config). Within it, these
#: paths cannot move the snapshot: where and how often metrics are kept. A write that changes
#: only these, or only paths outside ``telemetry`` (the harness a recorder labels, any other
#: setting), keeps the epoch (the rebuilt recorder's snapshot is compared in
#: :func:`note_built`); any other ``telemetry`` path, or a change that names no paths, makes
#: it stale.
_KEEPS_CONSENT = (
    "telemetry.local_dir",
    "telemetry.export_interval_seconds",
    "telemetry.retention_days",
    "telemetry.max_total_mb",
)


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + ".")


def _moves_consent(change: object) -> bool:
    changed = getattr(change, "changed", None)
    if not isinstance(changed, (set, frozenset)) or not changed:
        return True
    return any(
        _under(str(path), "telemetry")
        and not any(_under(str(path), keep) for keep in _KEEPS_CONSENT)
        for path in changed
    )


def note_config_write(change: object = None) -> None:
    """The config watcher is applying *change*: the epoch is stale unless the change can
    move no part of the snapshot (:data:`_KEEPS_CONSENT`). Takes no I/O."""
    global _stale
    if not _moves_consent(change):
        return
    with _lock:
        _stale = True


def _digest(name: str) -> str:
    # A personal id is not written out as itself: only whether it moved matters.
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def last_named_as_itself(app: str) -> bool:
    """Whether *app*'s last known exported name is its own name. Call from the
    ``label_of`` that :func:`publishing` hands ``named``: the lock is held there."""
    return _named.get(app) == _digest(app)


@contextlib.contextmanager
def publishing() -> Iterator[Callable[[Iterable[str], Callable[[str], Optional[str]]], bool]]:
    """Hold the epoch lock while new app names are published: no pass counts a row
    meanwhile, so a hold sees one name and one move count per app throughout. Yields
    ``named(apps, label_of)``, to call once the new names are out: each of *apps* (and each
    app named before) whose exported name ``label_of`` gives (``None``: unknown just now)
    differs from its last known one counts one more move, so only its queued lines stop
    counting. It answers whether anything changed; then :func:`persist`."""

    def named(apps: Iterable[str], label_of: Callable[[str], Optional[str]]) -> bool:
        if _live is not None and not _live[0]:
            # Recording is off: every line is void, and turning it on starts a new epoch, so
            # no name is kept (none reaches the epoch file while the operator opted out).
            changed = bool(_named or _moves)
            _named.clear()
            _moves.clear()
            return changed
        changed = False
        for app in set(apps) | set(_named):
            label = label_of(app)
            if label is None:
                continue  # unknown, not moved: its last name stays
            digest = _digest(label)
            if _named.get(app) == digest:
                continue
            if app in _named:
                _moves[app] = _moves.get(app, 0) + 1
            _named[app] = digest
            changed = True
        return changed

    global _stale
    if not _load():
        # The last names are unknown, so a move cannot be told: the epoch read later is not
        # trusted (``_load`` keeps the mark).
        with _lock:
            _stale = True
    with _lock:
        yield named


def name_moves(app: str) -> int:
    """How often *app*'s exported name moved under the current epoch."""
    with _lock:
        return _moves.get(app, 0)


def written_moves(app: str) -> Optional[int]:
    """*app*'s move count once :data:`EPOCH_FILE` holds its move count and last name as they
    are now; ``None`` while that write is outstanding. A token told from a count not yet
    written, or a row counted under it, would be void after a restart that reads the file as
    it was, so neither happens until then."""
    with _lock:
        return written_moves_held(app)


def written_moves_held(app: str) -> Optional[int]:
    """:func:`written_moves` for a caller inside :func:`held` (the lock is already taken)."""
    if _written is None:
        return None
    moves, named = _written[4]
    if dict(moves).get(app, 0) != _moves.get(app, 0) or dict(named).get(app) != _named.get(app):
        return None
    return _moves.get(app, 0)


def named_apps() -> frozenset[str]:
    """The apps whose last name or move count is kept under the current epoch."""
    with _lock:
        return frozenset(_named) | frozenset(_moves)


def forget(apps: Iterable[str], still_gone: Callable[[str], bool]) -> bool:
    """Drop the kept name and move count of each of *apps*: uninstalled, with no queued line
    left that its old token could count. *still_gone* is asked again under the lock names
    are published under, so a name published meanwhile is kept. Whether anything was
    dropped; then :func:`persist`. Its next install starts at no move, as an app never
    named does."""
    changed = False
    with _lock:
        for app in apps:
            if not still_gone(app):
                continue
            changed = _named.pop(app, None) is not None or changed
            changed = _moves.pop(app, None) is not None or changed
    return changed


def _moves_key() -> tuple:
    return (tuple(sorted(_moves.items())), tuple(sorted(_named.items())))


def _table(value: object, kind: type) -> dict:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and type(v) is kind}


def _path():
    from kiro_crew.config.paths import data_home

    return data_home() / EPOCH_FILE


def _load() -> bool:
    """Read :data:`EPOCH_FILE` once; whether the epoch is known now. A missing or torn file
    starts a new epoch; one that cannot be read just now leaves it unknown (try again)."""
    global _epoch, _snapshot, _stale, _written, _config_at
    with _lock:
        if _epoch is not None:
            return True
    try:
        raw = _path().read_bytes()
    except FileNotFoundError:
        raw = b""
    except OSError:
        logger.debug("app telemetry epoch not read; trying again next pass", exc_info=True)
        return False
    config_now = _config_written_at()
    try:
        loaded = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        loaded = None
    data: dict = loaded if isinstance(loaded, dict) else {}
    epoch, snap, was_stale = data.get("epoch"), data.get("snapshot"), data.get("stale")
    at = data.get("config_at")
    config_at = at if isinstance(at, str) else None
    # A config write this process never saw (made while no gateway ran) may have turned
    # consent off and on again, or removed an overlay: an epoch that vouches for other config
    # files (each one's presence, write time and size) is not trusted.
    edited_since = config_now is None or config_at != config_now[1]
    valid = (
        isinstance(epoch, str)
        and isinstance(snap, list)
        and len(snap) == 3
        and isinstance(snap[0], bool)
        and isinstance(snap[1], str)
        and isinstance(snap[2], bool)
    )
    with _lock:
        if _epoch is None:
            if valid:
                assert isinstance(epoch, str) and isinstance(snap, list)
                _epoch, _snapshot, _config_at = epoch, (snap[0], snap[1], snap[2]), config_at
                _moves.clear()
                _moves.update((k, v) for k, v in _table(data.get("moves"), int).items() if v > 0)
                _named.clear()
                _named.update(_table(data.get("named"), str))
                _written = (_epoch, _snapshot, was_stale is True, config_at, _moves_key())
                _stale = _stale or was_stale is not False or edited_since
                if _live is not None and _live != _snapshot:
                    _stale = True
            else:
                _epoch, _snapshot, _stale = _new_epoch(), None, True
                _moves.clear()
                _named.clear()
    return True


def _config_written_at() -> Optional[tuple[int, str]]:
    """When ``config.json`` or ``config.local.json`` was last written, in ns (``0`` when
    neither exists), and a fingerprint of both: each file's presence, write time and size,
    so removing the older one moves it too. ``None`` when that cannot be told (so an epoch
    is not trusted)."""
    from kiro_crew.config.loader_locations import config_local_path, config_path

    newest = 0
    parts: list[str] = []
    for config in (config_path(), config_local_path()):
        found = known_read.stat(config)
        if not isinstance(found, known_read.Known):
            return None
        if found.value is None:
            parts.append("-")
            continue
        info = found.value
        newest = max(newest, info.st_mtime_ns)
        parts.append(f"{info.st_mtime_ns}:{info.st_size}")
    return newest, hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _write() -> bool:
    """Write the epoch, its snapshot and the stale mark when they moved; whether the file
    holds what this process has now."""
    global _written
    from kiro_crew.atomic_write import atomic_write

    with _write_lock:  # the state is read inside it, so the last write is the newest state
        with _lock:
            want = (_epoch, _snapshot, _stale or not _vouched, _config_at, _moves_key())
        if want == _written:
            return True
        epoch, snapshot, stale, config_at, moves = want
        try:
            atomic_write(
                _path(),
                json.dumps(
                    {
                        "v": 1,
                        "epoch": epoch,
                        "snapshot": snapshot,
                        "stale": stale,
                        "config_at": config_at,
                        "moves": dict(moves[0]),
                        "named": dict(moves[1]),
                    }
                ),
                fsync=True,
            )
        except OSError:
            logger.debug("app telemetry epoch not written", exc_info=True)
            return False
        with _lock:
            _written = want
    return True


def persist(*, owner: bool = False) -> None:
    """Write a change's stale mark now (or, at the drain's start, that this process has not
    vouched yet), off the event loop; once more when that fails, then a warning (the next
    drain pass writes it too). Never raises.

    Only the process that runs the drain writes :data:`EPOCH_FILE`: the drain's start
    passes *owner*, and a pass makes its process the owner too. Any other process that runs
    the consent worker (the MCP daemon, a stdio server) keeps its state to itself."""
    global _owner
    if owner:
        _owner = True
    if not _owner:
        return
    try:
        if not _load():
            _warn_once(False)  # the change stays in memory only: say so, as a failed write does
            return
        if not (_write() or _write()):
            logger.warning(
                "app telemetry: a consent change could not be written to %s; the next pass "
                "tries again, and a restart before then may keep the old epoch",
                EPOCH_FILE,
            )
    except Exception:
        logger.debug("app telemetry epoch not persisted", exc_info=True)


def refresh() -> None:
    """At the start of a drain pass: load the epoch, issue a new one for the live snapshot
    when it is stale, and write it. Off the event loop. Never raises."""
    global _epoch, _snapshot, _stale, _vouched, _config_at, _owner
    _owner = True  # this process drains, so it alone writes the file
    try:
        if not _load():
            _warn_once(False)
            return
        config_now = _config_written_at()  # read before the check: a later write is not vouched
        settled = config_now is not None and (
            config_now[0] == 0 or time.time_ns() - config_now[0] >= CONFIG_SETTLED_SECS * 1e9
        )
        with _lock:
            if _stale and _live is not None:
                _epoch, _snapshot, _stale = _new_epoch(), _live, False
                _moves.clear()  # every line of the old epoch is void: no move to remember
                for app in [a for a, d in _named.items() if d == _digest("private")]:
                    del _named[app]  # a private app's last name guards no line of the new epoch
            if not _stale and _live is not None and _live == _snapshot:
                _vouched = True
                if settled and config_now is not None:
                    _config_at = config_now[1]
        _warn_once(_write())
    except Exception:
        logger.debug("app telemetry epoch not refreshed", exc_info=True)


def _warn_once(written: bool) -> None:
    """While the epoch cannot be written nothing is counted or told: say so once per streak."""
    global _warned
    if written:
        _warned = False
        return
    if not _warned:
        _warned = True
        logger.warning(
            "app telemetry: %s could not be read or written in the data home; app usage "
            "events are neither counted nor told an epoch until it can",
            EPOCH_FILE,
        )


def _usable_locked() -> bool:
    return (
        _epoch is not None
        and not _stale
        and _live is not None
        and _live == _snapshot
        and _written is not None
        and _written[:3] == (_epoch, _snapshot, False)
    )


def live_recording() -> Optional[bool]:
    """Whether the installed recorder records; ``None`` while none is installed."""
    with _lock:
        return None if _live is None else _live[0]


def current() -> Optional[tuple[str, Snapshot, int]]:
    """The epoch apps are told and events count under, its snapshot, and the generation
    of the recorder it belongs to; ``None`` while it is stale, unknown or not yet written,
    or no recorder is live. Call with the provider's lock held to pair it with a recorder."""
    with _lock:
        if not _usable_locked():
            return None
        assert _epoch is not None and _snapshot is not None
        return _epoch, _snapshot, _generation


def may_count(epoch: str) -> bool:
    """Whether a row of *epoch* can still be counted by a later pass: it is the current
    epoch and nothing has made it stale (a stale epoch is always replaced, never revived)."""
    with _lock:
        return _epoch == epoch and not _stale


@contextlib.contextmanager
def held(epoch: str, generation: int) -> Iterator[bool]:
    """Hold the epoch lock; whether *epoch* is still current for the recorder of
    *generation*. Record under it: no install, detach or config write lands meanwhile."""
    with _lock:
        yield _usable_locked() and _epoch == epoch and _generation == generation


def reset_for_testing() -> None:
    """Forget the epoch, as a fresh process would; the file stays. Test isolation only."""
    global _epoch, _snapshot, _live, _last, _stale, _written, _generation, _warned, _vouched
    global _config_at, _owner
    with _lock:
        _epoch = _snapshot = _live = _last = _written = _config_at = None
        _stale = _warned = _vouched = _owner = False
        _generation = 0
        _moves.clear()
        _named.clear()
