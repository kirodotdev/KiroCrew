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
told the epoch and before anything is counted under it. A drain pass that finds the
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
from typing import Any, Iterator, Optional

logger = logging.getLogger(__name__)

#: The file in the data home that keeps the epoch across restarts.
EPOCH_FILE = "app_telemetry_epoch.json"

Snapshot = tuple[bool, bool, bool]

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
_config_at: Optional[int] = None  # process-cache-ok: reset per test (conftest)
#: What :data:`EPOCH_FILE` last received from this process.
#: The exported names the epoch was issued under (:func:`note_app_names`), as digests.
_names: Optional[dict[str, Any]] = None  # process-cache-ok: reset per test (conftest)
_Written = tuple[Optional[str], Optional[Snapshot], bool, Optional[int], str]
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
) -> None:
    """A recorder was installed with *consent*, *outbound* (``outbound_consented``, ``None``
    with no destination) and *personal* (``personal_ids``). Called under the provider's
    lock. With *outbound* unset it is the consent worker's placeholder before a rebuild: an
    off recorder for a withdrawal, nothing live yet otherwise. That makes the epoch stale
    when recording or export permission moved against the last recorder installed (a
    rebuild for a harness or an endpoint keeps it)."""
    global _live, _last, _stale, _generation
    with _lock:
        _generation += 1
        if outbound is _UNSET:
            _live = (False, False, False) if consent is False else None
            if export_moved or _last is None or _last[0] != (consent is True):
                _stale = True
            if consent is False:
                _last = _live
            return
        if consent is None:
            _live = None  # consent unknown (config unreadable): nothing counts, nothing goes
            return
        _live = _last = (consent is True, outbound is True, personal is True)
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


def _digests(names: dict[str, str]) -> dict[str, str]:
    # A personal id is not written out as itself: only whether it moved matters.
    return {app: hashlib.sha256(name.encode()).hexdigest()[:16] for app, name in names.items()}


def note_app_names(
    public: dict[str, str],
    personal: Optional[dict[str, str]],
    *,
    unknown: frozenset[str] = frozenset(),
) -> bool:
    """The exported names the app labels will carry from now on: *public* (each app with a
    public id) and *personal* (each personal app's id, ``None`` while personal ids are not
    named). Call before the new names are published, off the loop; then :func:`persist`.

    When an app the last names had named is gone from them or named otherwise (dev mode,
    an uninstall, another registry), the epoch is stale, so a line queued under one name is
    never counted under another. The names are kept in :data:`EPOCH_FILE`, so a name that
    moved while no gateway ran is seen too. Personal ids are compared only while they are
    named on both sides (whether they are named is in the snapshot). An app in *unknown*
    (its install record did not read this scan) is not a move: its last name is kept until
    a scan reads it. Whether it moved.

    shortcut: every app's queued lines go with a move, not only that app's, and a name that
    moved and moved back while no gateway ran is not seen; key the epoch per app, and vouch
    for the install records' times as for the config's, if either matters."""
    global _stale, _names
    if not _load():
        # The epoch is unknown, so whether a name moved cannot be told: the epoch read
        # later is not trusted (``_load`` keeps the mark), and these names are not kept.
        with _lock:
            _stale = True
        return True
    pub, per = _digests(public), None if personal is None else _digests(personal)
    with _lock:
        old = _names
        moved = False
        if old is not None:
            # An unread app keeps the name it had: an incomplete scan is not a removal.
            pub = {**{a: d for a, d in old["public"].items() if a in unknown}, **pub}
            moved = any(pub.get(app) != d for app, d in old["public"].items())
            if per is not None and old["personal"] is not None:
                moved = moved or any(per.get(app) != d for app, d in old["personal"].items())
        if moved:
            _stale = True
        _names = {
            "public": pub,
            "personal": per if per is not None else (old or {}).get("personal"),
        }
    return moved


@contextlib.contextmanager
def publishing(moved: bool) -> Iterator[None]:
    """Hold the epoch lock while new app names are published (after :func:`note_app_names`
    said whether they *moved*): no pass issues an epoch or counts a row meanwhile, and a
    move leaves the epoch stale once the names are out, so an epoch a pass issued under the
    old names in between is replaced too."""
    global _stale
    with _lock:
        try:
            yield
        finally:
            if moved:
                _stale = True


def _names_key(names: Optional[dict[str, Any]]) -> str:
    """*names* as one comparable string (what :data:`_written` holds); empty for none."""
    return "" if names is None else json.dumps(names, sort_keys=True)


def _names_from(value: object) -> Optional[dict[str, Any]]:
    def table(t: object) -> bool:
        return isinstance(t, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in t.items()
        )

    if not isinstance(value, dict) or not table(value.get("public")):
        return None
    personal = value.get("personal")
    if personal is not None and not table(personal):
        return None
    return {"public": value["public"], "personal": personal}


def _path():
    from kiro_crew.config.paths import data_home

    return data_home() / EPOCH_FILE


def _load() -> bool:
    """Read :data:`EPOCH_FILE` once; whether the epoch is known now. A missing or torn file
    starts a new epoch; one that cannot be read just now leaves it unknown (try again)."""
    global _epoch, _snapshot, _stale, _written, _config_at, _names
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
    config_at = at if type(at) is int else None
    # A config write this process never saw (made while no gateway ran) may have turned
    # consent off and on again: an epoch that vouches for another config time is not trusted.
    edited_since = config_now is None or config_at != config_now
    valid = (
        isinstance(epoch, str)
        and isinstance(snap, list)
        and len(snap) == 3
        and all(isinstance(x, bool) for x in snap)
    )
    with _lock:
        if _epoch is None:
            if valid:
                assert isinstance(epoch, str) and isinstance(snap, list)
                _epoch, _snapshot, _config_at = epoch, (snap[0], snap[1], snap[2]), config_at
                _names = _names_from(data.get("names"))
                _written = (_epoch, _snapshot, was_stale is True, config_at, _names_key(_names))
                _stale = _stale or was_stale is not False or edited_since
                if _live is not None and _live != _snapshot:
                    _stale = True
            else:
                _epoch, _snapshot, _stale = _new_epoch(), None, True
    return True


def _config_written_at() -> Optional[int]:
    """When ``config.json`` or ``config.local.json`` was last written, in ns; ``None`` when
    that cannot be told (so an epoch is not trusted), ``0`` when neither exists."""
    from kiro_crew.config.loader_locations import config_local_path, config_path

    newest = 0
    for config in (config_path(), config_local_path()):
        try:
            newest = max(newest, config.stat().st_mtime_ns)
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return newest


def _write() -> bool:
    """Write the epoch, its snapshot and the stale mark when they moved; whether the file
    holds what this process has now."""
    global _written
    from kiro_crew.atomic_write import atomic_write

    with _write_lock:  # the state is read inside it, so the last write is the newest state
        with _lock:
            want = (_epoch, _snapshot, _stale or not _vouched, _config_at, _names_key(_names))
        if want == _written:
            return True
        epoch, snapshot, stale, config_at, names = want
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
                        "names": json.loads(names) if names else None,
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
            config_now == 0 or time.time_ns() - config_now >= CONFIG_SETTLED_SECS * 1e9
        )
        with _lock:
            if _stale and _live is not None:
                _epoch, _snapshot, _stale = _new_epoch(), _live, False
            if not _stale and _live is not None and _live == _snapshot:
                _vouched = True
                if settled:
                    _config_at = config_now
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
    global _config_at, _owner, _names
    with _lock:
        _epoch = _snapshot = _live = _last = _written = _config_at = _names = None
        _stale = _warned = _vouched = _owner = False
        _generation = 0
