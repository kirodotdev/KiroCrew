"""The consent epoch the app-event drain (:mod:`kiro_crew.metrics.app_events`) counts under.

An app stamps each event it queues with the epoch it read from its consent file. An
epoch is a random token issued for one consent snapshot: recording on, and where export
goes. Anything that may have moved the snapshot makes the epoch stale: a config write the
watcher applies (:func:`note_config_write`), a withdrawal or opt-in the consent worker
applies, an install whose snapshot differs (:func:`note_built`), or a live telemetry
policy change (:func:`policy_changing`). At its next pass the drain
issues a new epoch for the snapshot of the live recorder (:func:`refresh`) and counts only
events of the current epoch, so an event written under a consent that has since changed,
however briefly, is never counted.

**In memory only.** Each gateway start issues a new epoch at its first pass, so an event
an app queued before a restart is dropped as ``old_epoch`` (counted in the drain's cap
log), never counted under whatever consent the new start reads. Nothing is written to disk.

**One lock.** The drain checks the epoch and records under :data:`_lock`
(:func:`held`); the provider takes it to install or detach a recorder, so a withdrawal
cannot land between the drain's check and its counter write. A live telemetry-policy
swap fences counts and epoch refresh under the same lock, then releases it before
context-install callbacks run. No pass can refresh until the install finishes.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import threading
from typing import Any, Callable, Iterable, Iterator, Optional

logger = logging.getLogger(__name__)

#: Recording on; where export goes (``"<level>:<destinations>"``: :data:`EXPORT_NONE`,
#: :data:`EXPORT_BUILTIN` or :data:`EXPORT_OPTED_IN`, then a fingerprint of the destinations
#: the points reach).
Snapshot = tuple[bool, str]

#: Nothing leaves the machine.
EXPORT_NONE = 0
#: Only the built-in Kiro destination receives points (recording on, no explicit opt-in).
EXPORT_BUILTIN = 1
#: The configured destinations receive points too (an explicit opt-in).
EXPORT_OPTED_IN = 2

#: The provider holds its own lock first, then this one; the drain only this one.
_lock = threading.Lock()
#: The current epoch and the snapshot it was issued for; ``None`` until the first pass.
_epoch: Optional[str] = None  # process-cache-ok: reset per test (conftest)
_snapshot: Optional[Snapshot] = None  # process-cache-ok: reset per test (conftest)
#: The snapshot of the installed recorder; ``None`` while none is (detached, rebuilding).
_live: Optional[Snapshot] = None
#: The snapshot of the last recorder installed, kept across a detach, so a rebuild after a
#: config write can tell whether consent moved.
_last: Optional[Snapshot] = None  # process-cache-ok: reset per test (conftest)
#: Something may have moved the snapshot since the epoch was issued.
_stale = False
#: Live policy installs in flight; no count or epoch refresh may cross one.
_policy_updates = 0
#: How often each app's exported name moved under the current epoch (``app_events``
#: binds an app's lines to its name and this count): only a moved app's queued lines stop
#: counting. Emptied with each new epoch.
_moves: dict[str, int] = {}  # process-cache-ok: reset per test (conftest)
#: Each app's last known exported name.
_named: dict[str, str] = {}  # process-cache-ok: reset per test (conftest)
#: Last successfully written token per app, retained across epoch changes until forgotten.
_issued: dict[str, str] = {}  # process-cache-ok: pruned with app names, reset per test
#: Endpoints of the collectors the last recorder build attached.
_attached: tuple[str, ...] = ()  # process-cache-ok: reset per test (conftest)
#: Moves at every install and detach, so a pass can tell its recorder is still the live one.
_generation = 0
_UNSET = object()


def _new_epoch() -> str:
    return secrets.token_hex(8)


def note_built(
    consent: Optional[bool],
    outbound: object = _UNSET,
    *,
    export_moved: bool = False,
    exports: Optional[str] = "",
) -> None:
    """A recorder was installed with *consent*, *outbound* (``outbound_consented``, ``None``
    with no destination) and *exports* (a fingerprint of the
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
            _live = (False, f"{EXPORT_NONE}:") if consent is False else None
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
        _live = _last = (consent is True, f"{level}:{exports if level else ''}")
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
#: destinations; the environment pins are no config). Within it, these
#: paths cannot move the snapshot: where and how often metrics are kept, traces and spend
#: alerts. A write that changes
#: only these, or only paths outside ``telemetry`` (the harness a recorder labels, any other
#: setting), keeps the epoch (the rebuilt recorder's snapshot is compared in
#: :func:`note_built`); any other ``telemetry`` path, or a change that names no paths, makes
#: it stale.
_KEEPS_CONSENT = (
    "telemetry.beacon_endpoint",  # heartbeat destination, not product metrics
    "telemetry.local_dir",
    "telemetry.export_interval_seconds",
    "telemetry.retention_days",
    "telemetry.max_total_mb",
    # Traces and spend alerts: no metrics recording or destination reads them.
    "telemetry.traces_enabled",
    "telemetry.traces_otlp_endpoint",
    "telemetry.traces_otlp_headers_secret",
    "telemetry.traces_otlp_headers_env",
    "telemetry.traces_conductor_mode",
    "telemetry.accept_traceparent",
    "telemetry.plan_alert_pcts",
    "telemetry.day_spike_factor",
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


@contextlib.contextmanager
def policy_changing(before: object, after: object) -> Iterator[None]:
    """Fence counts and epoch refresh across a live telemetry-policy install.

    A move is a policy collector that changed, or an attached collector (``note_attached``)
    whose permission changed, denial or restoration; an allowlist edit that leaves every
    attached collector as it was keeps the epoch.
    """
    from kiro_crew.metrics.otlp_governance import _decide, hosts_of, policy_endpoint

    global _stale, _policy_updates
    with _lock:  # fence first, so no pass counts or refreshes while the move is judged
        _policy_updates += 1
        attached = _attached
    try:
        moved = policy_endpoint(before) != policy_endpoint(after) or any(
            _decide(before, hosts_of(e))[0] != _decide(after, hosts_of(e))[0] for e in attached
        )
    except Exception:
        moved = True  # unreadable: a move, so no row crosses an unknown change
    with _lock:
        if moved:
            _stale = True
    try:
        yield  # context-install callbacks run without holding the epoch lock
    finally:
        with _lock:
            _policy_updates -= 1


def note_attached(destinations: Iterable[Any]) -> None:
    """Remember the endpoints of the collectors a recorder build attached, so a live
    policy install can tell whether one of them changed permission. Kept as a union over
    builds (a failed or superseded build included): an extra endpoint can only move the
    epoch needlessly, a missing one could let a row cross a deny/permit cycle."""
    global _attached
    endpoints = {str(getattr(d, "endpoint", "") or "") for d in destinations}
    with _lock:
        _attached = tuple(sorted(set(_attached) | endpoints))


def note_issued(app: str, epoch: str) -> None:
    """Remember the token successfully written to this app, not merely its file shape."""
    with _lock:
        _issued[app] = epoch


def was_issued(app: str, epoch: str) -> bool:
    """Whether this process wrote this app's retained consent token."""
    with _lock:
        return _issued.get(app) == epoch


@contextlib.contextmanager
def publishing() -> Iterator[Callable[[Iterable[str], Callable[[str], Optional[str]]], bool]]:
    """Hold the epoch lock while new app names are published: no pass counts a row
    meanwhile, so a hold sees one name and one move count per app throughout. Yields
    ``named(apps, label_of)``, to call once the new names are out: each of *apps* (and each
    app named before) whose exported name ``label_of`` gives (``None``: unknown just now)
    differs from its last known one counts one more move, so only its queued lines stop
    counting. It answers whether anything changed."""

    def named(apps: Iterable[str], label_of: Callable[[str], Optional[str]]) -> bool:
        if _live is not None and not _live[0]:
            # Recording is off: every line is void, and turning it on starts a new epoch, so
            # no name is kept while the operator opted out.
            changed = bool(_named or _moves)
            _named.clear()
            _moves.clear()
            return changed
        changed = False
        for app in set(apps) | set(_named):
            label = label_of(app)
            if label is None:
                continue  # unknown, not moved: its last name stays
            if _named.get(app) == label:
                continue
            if app in _named:
                _moves[app] = _moves.get(app, 0) + 1
            _named[app] = label
            changed = True
        return changed

    with _lock:
        yield named


def name_moves(app: str) -> int:
    """How often *app*'s exported name moved under the current epoch."""
    with _lock:
        return _moves.get(app, 0)


def name_moves_held(app: str) -> int:
    """:func:`name_moves`, with the epoch lock already held (:func:`held`)."""
    return _moves.get(app, 0)


def named_apps() -> frozenset[str]:
    """Apps with a kept name, move count or last successfully written consent token."""
    with _lock:
        return frozenset(_named) | frozenset(_moves) | frozenset(_issued)


def forget(apps: Iterable[str], still_gone: Callable[[str], bool]) -> bool:
    """Drop the name, move count and issued token of each of *apps*: uninstalled, with no queued line
    left that its old token could count. *still_gone* is asked again under the lock names
    are published under, so a name published meanwhile is kept. Whether anything was
    dropped. Its next install starts at no move, as an app never
    named does."""
    changed = False
    with _lock:
        for app in apps:
            if not still_gone(app):
                continue
            changed = _named.pop(app, None) is not None or changed
            changed = _moves.pop(app, None) is not None or changed
            changed = _issued.pop(app, None) is not None or changed
    return changed


def refresh() -> None:
    """At the start of a drain pass: issue a new epoch for the live snapshot when there is
    none yet (a new gateway start) or it is stale. Never raises."""
    global _epoch, _snapshot, _stale
    with _lock:
        if not _policy_updates and (_epoch is None or _stale) and _live is not None:
            _epoch, _snapshot, _stale = _new_epoch(), _live, False
            _moves.clear()  # every line of the old epoch is void: no move to remember
            for app in [a for a, label in _named.items() if label == "private"]:
                del _named[app]  # a private app's last name guards no line of the new epoch


def _usable_locked() -> bool:
    return (
        not _policy_updates
        and _epoch is not None
        and not _stale
        and _live is not None
        and _live == _snapshot
    )


def live_recording() -> Optional[bool]:
    """Whether the installed recorder records; ``None`` while none is installed."""
    with _lock:
        return None if _live is None else _live[0]


def current() -> Optional[tuple[str, Snapshot, int]]:
    """The epoch apps are told and events count under, its snapshot, and the generation
    of the recorder it belongs to; ``None`` while it is stale or not yet issued,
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
    """Forget the epoch, as a fresh process would. Test isolation only."""
    global _epoch, _snapshot, _live, _last, _stale, _generation, _policy_updates, _attached
    with _lock:
        _epoch = _snapshot = _live = _last = None
        _stale = False
        _generation = 0
        _policy_updates = 0
        _moves.clear()
        _named.clear()
        _issued.clear()
        _attached = ()
