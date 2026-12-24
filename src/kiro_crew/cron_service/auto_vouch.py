"""A job's ``auto`` approval and Bot owner grant count only when Kiro Crew wrote them.

The sandbox seals the store's directory ``cron-store`` read-only, but only a sandbox
started by a build that has that seal. Before it, the store was a read-write sandbox
leaf. A sandbox an earlier build started keeps its mounts for as long as any process
in it lives, including one that left its session in the background (there is no PID
namespace), so after an upgrade it can still write ``cron-store/crons.json``, and the
running gateway loads a changed file on its next tick. Every such build hides
``token_signing.key`` and ``cron-history`` from its sandboxes: both became hidden
leaves in the same change. That writer can set ``"approval_mode": "auto"`` on a job,
but it cannot read the key the record MAC is derived from, and it cannot read, write or
delete the record, which lives under ``cron-history``. That is the writer this module
stops; the seal stops the rest. The ``cron_add`` / ``cron_update`` tools and
``POST /api/crons`` refuse ``auto``; a direct file write skipped them.

The fix keeps every writer working and changes what a fire trusts:

* Every write made OUTSIDE a sandbox (the gateway, the owner's ``kirocrew cron``
  CLI, the start-time store migrations) goes through :func:`publish_store`. It
  records a MAC of each job record that carries a grant (``auto``, ``trust_reads``,
  or a Bot owner grant) in ``cron-history/auto-approval/`` (:data:`VOUCH_PARTS`). ``cron-history``
  is a HIDDEN leaf of every sandbox, made when the cron service starts, so no
  sandboxed process can read or write the record, whichever build started it.
* Every load outside a sandbox runs :func:`strip_unvouched_jobs` (or
  :func:`strip_unvouched_records` for a raw-JSON writer). A granted record with no
  matching MAC keeps loading and keeps running, but loses the grant: each tool call
  asks, until the owner turns ``auto`` on again (Schedule page, CLI), which writes
  through :func:`publish_store` and vouches it.

The MAC covers the WHOLE record, so a sandboxed edit of any field of an ``auto`` job
(message, command, session, agent) drops its ``auto`` too. Records without a grant
are never touched: a job a sandboxed writer adds or edits keeps working as before,
just asking for approval.

First start of this build over a store that already existed (no vouch file and no
baseline yet): the store as it is now is vouched once, so owner-set ``auto`` jobs
keep working. A host load with no store records an empty vouch and the baseline, so
a job with auto written later by any writer is not trusted on first use, and a
vouch file missing beside the baseline trusts no grant. A vouch file planted by a
process that could not read the signing key carries no valid MAC, so it vouches
nothing.

Inside a sandbox nothing here runs: ``cron-history`` is masked there, and an in-sandbox load
must never strip and save the owner's grants. ``cli.main()`` drops
``KIROCREW_SANDBOX_ACTIVE`` before any subcommand, so the check reads what survives it:
the entry point's launch mark and the kernel/cgroup confinement evidence. A process
that cannot read the vouch file at all (a mask that refuses the read, as Seatbelt
does) cannot judge either, so it strips nothing and vouches nothing. Only the host can
read the record, and nothing in a sandbox can make the host's copy unreadable.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
import weakref
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from kiro_crew.cron_service.approval_modes import READS, is_grant
from kiro_crew.cron_service.store import CronStoreBusy

logger = logging.getLogger("kiro_crew.cron")

#: The directory holding the vouch file, under the data home. Its first part,
#: ``cron-history``, is HIDDEN in every sandbox (``sandbox_leaves._CREW_HIDDEN_LEAVES``),
#: made by the cron service at gateway start, before any spawn, and refused to agent file tools
#: (``security.paths_lists``). It has been hidden for as long as ``token_signing.key``
#: has, so a sandbox that cannot read the MAC key cannot touch the record either.
VOUCH_PARTS: tuple[str, str] = ("cron-history", "auto-approval")
_VOUCH_FILE = "auto.json"
#: Written with the first vouch file. A missing vouch file beside it means the vouch
#: was lost, not that this is the one-time upgrade, so no grant is trusted.
_BASELINE_FILE = "baseline"
_LOCK_FILE = ".lock"
#: Bound on waiting for another vouch writer. Each holder does one small file write.
_LOCK_TIMEOUT_SECS = 5.0
_LOCK_POLL_SECS = 0.01
#: Bound on waiting for a save in another process to finish, when a load sees a store
#: record whose MAC that save marked pending. The save holds the mark only between
#: its store write and its prune, so a mark that outlasts this is a stopped save.
_PENDING_WAIT_SECS = 2.0

#: The store directories whose last save could not use the record's lock, or could not
#: drop the records it replaced (each is marked pending in the record then).
#: While it holds any (and while :data:`_unchecked_jobs` or :data:`_unchecked` does), no job
#: fires with auto approval or a Bot owner grant; the stored fields are left as they
#: are, so a save never turns the owner's auto off. A store leaves it at its own next save
#: that brings its record up to date: nothing that store replaced is vouched after that.
_auto_withheld: set[str] = set()
#: Per store directory, the grants (:func:`_grant_of`) a save that could not update the record
#: added, dropped or changed. None is honoured, in an old store put back either, until the store's
#: next save that can update it. A grant turned on again, in any process, is another one.
_stale_grants: dict[str, set[tuple[str, str]]] = {}

#: Per store directory, the ids of granted records a raw-record writer read while the
#: record could not be checked. No save signs them unless their record was
#: already vouched, so a grant never checked is never signed. A raw-record writer keeps no job
#: list, so a later load of the store that can check the record empties the set.
#: The writer's own save also gets its ids passed in
#: (:func:`strip_unvouched_records`), so such a load in the middle of it changes nothing.
_unchecked: dict[str, set[str]] = {}

#: Per store directory, by ``id()``, the granted jobs a cron service loaded while the
#: record could not be checked, held weakly: an entry goes when its job object does.
#: While one is alive (in that service's job list, or in a run that started with it),
#: auto is withheld, and a save by that service does not sign its grant unless already
#: vouched (:func:`unchecked_job_ids`). A later load that can check the record replaces
#: the service's whole list, judging every record again as a restart does, so the old
#: jobs go with it. A copy holds the grant too, so the one copy a save writes in a job's
#: place (the held-run-record save) is held as well (:func:`carry_unchecked`), and so
#: are the jobs of a save that could not check the record (:func:`hold_unchecked`). Written on
#: worker threads and read on the event loop: every access holds :data:`_unchecked_guard`.
_unchecked_jobs: dict[str, weakref.WeakValueDictionary[int, Any]] = {}
_unchecked_guard = threading.Lock()
_MAC_LABEL = b"kirocrew-cron-auto-vouch-v1"

#: The note a stripped job carries on the Schedule page until its next run.
STRIPPED_NOTE = (
    "Auto approval was turned off: this job was changed outside Kiro Crew (a hand "
    "edit, a restore from backup, or an older version). If that was you, turn it "
    "back on: on the Schedule page, open the job, set its Approval field to "
    "Trust or Reads and save; or run `kirocrew cron update <id> --approval-mode trust` "
    "(Trust: every call runs) or `--approval-mode trust_reads` (Reads)."
)


#: The same note as an earlier build saved it on a job, which names the old field
#: label. A job may still carry it, so turning a grant back on clears it too.
LEGACY_STRIPPED_NOTE = (
    "Auto approval was turned off: this job was changed outside Kiro Crew (a hand "
    "edit, a restore from backup, or an older version). If that was you, turn it "
    "back on: on the Schedule page, open the job, set its Approval field to "
    "Auto-approve and save; or run `kirocrew cron update <id> --approval-mode auto`."
)


#: The note an auto job carries while the host cannot read its approval record.
WITHHELD_NOTE = (
    "Auto approval is paused: Kiro Crew cannot read or update its approval record "
    "(cron-history/auto-approval/auto.json in the data home). Make that file readable by the user "
    "Kiro Crew runs as. Auto approval comes back by itself once Kiro Crew can check the file "
    "again; if it does not, restart. A job that runs or is changed while it is paused needs "
    "auto approval turned on again afterwards."
)


def withheld_note(job: Any) -> str | None:
    """:data:`WITHHELD_NOTE` when *job* has a grant this host cannot check now.

    Added where jobs are shown, never saved: the record stays as it was.
    """
    if not auto_withheld():
        return None
    return WITHHELD_NOTE if is_grant(job.approval_mode) or job.owner_member_id else None


def vouch_dir(store_dir: Path) -> Path:
    """The directory of the vouch file for the data home *store_dir*."""
    return store_dir.joinpath(*VOUCH_PARTS)


def baseline_missing(store_dir: Path) -> bool:
    """Whether no empty baseline was recorded yet (cheap: two stats)."""
    leaf = vouch_dir(store_dir)
    return not (leaf / _BASELINE_FILE).exists() and not (leaf / _VOUCH_FILE).exists()


class _CannotJudge(Exception):
    """This process cannot read the vouch file, so it may neither strip nor vouch."""


class _LockUnavailable(_CannotJudge):
    """The vouch lock cannot be opened, so the record must not be written."""


def _inside_sandbox() -> bool:
    from kiro_crew import sandbox_launch_mark
    from kiro_crew.sandbox_unavailable import agent_confinement_evidence

    return sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None


def _mac_key() -> bytes:
    """The record MAC key. Raises :class:`_CannotJudge` with no persisted signing key:
    a temporary key matches no recorded MAC, so it must not strip or vouch."""
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        return hmac.new(get_persisted_secret(), _MAC_LABEL, hashlib.sha256).digest()
    except Exception as exc:  # noqa: BLE001 - any failure reads as "cannot judge"
        raise _CannotJudge(f"no persisted signing key: {exc}") from exc


def _granted(record: Any) -> bool:
    """Whether *record* carries a grant a fire could auto-approve with."""
    if not isinstance(record, dict):
        return False
    return bool(
        is_grant(record.get("approval_mode"))
        or record.get("owner_member_id")
        or record.get("owner_approval_mode")
    )


def _grant_of(record: dict[str, Any]) -> tuple[str, str]:
    """Which grant *record* carries, the same in every form a store holds the job in."""
    return str(record.get("id")), str(record.get("grant_revision") or "")


#: How a store's metadata tells the loader to read a record's empty zone: whether
#: the store predates the local-zone default (its unzoned jobs fired in UTC) and
#: whether the job is listed as following the default. Signed with each unzoned
#: record, so a writer that edits only that metadata cannot move when it fires.
_Context = tuple[bool, frozenset[str]]


def _context_of(document: Any) -> _Context:
    from kiro_crew.cron_service.zone_default_migration import (
        follows_default_ids,
        predates_local_default,
    )

    if not isinstance(document, dict):
        return True, frozenset()
    return predates_local_default(document.get("version")), follows_default_ids(document)


def _zoned(record: dict[str, Any]) -> bool:
    zone = record.get("timezone")
    return isinstance(zone, str) and bool(zone.strip())


def _mac(key: bytes, record: dict[str, Any], context: _Context) -> str:
    if not _zoned(record):
        predates, follows = context
        record = {**record, "\u0000zone_context": [predates, str(record.get("id")) in follows]}
    text = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, text, hashlib.sha256).hexdigest()


def _vouch_path(store_dir: Path) -> Path:
    return vouch_dir(store_dir) / _VOUCH_FILE


def auto_withheld() -> bool:
    """Whether auto must not fire: this process holds a grant it could not check, or a
    store's record is not updated since a save that could not (:data:`_auto_withheld`)."""
    if _auto_withheld or any(_unchecked.values()):
        return True
    with _unchecked_guard:
        return any(len(held) for held in _unchecked_jobs.values())


def _warn_withheld() -> None:
    if not auto_withheld():
        logger.warning("cron auto vouch: unreadable; jobs fire without auto approval")


def _withhold(store_dir: Path) -> None:
    _warn_withheld()
    _auto_withheld.add(str(store_dir))


def unchecked_job_ids(store_dir: Path, jobs: Iterable[Any]) -> set[str]:
    """Ids of the job objects in *jobs* (by identity) that a load of *store_dir* could not
    check: what a save of *jobs* passes to :func:`publish_store` as ``unchecked``."""
    with _unchecked_guard:
        held = _unchecked_jobs.get(str(store_dir))
        if held is None:
            return set()
        return {str(job.id) for job in jobs if held.get(id(job)) is job}


def hold_unchecked(store_dir: Path, jobs: Iterable[Any]) -> None:
    """Hold each granted job object in *jobs* as unchecked (:data:`_unchecked_jobs`)."""
    granted = [j for j in jobs if is_grant(j.approval_mode) or j.owner_member_id]
    with _unchecked_guard:
        held = _unchecked_jobs.setdefault(str(store_dir), weakref.WeakValueDictionary())
        held.update((id(j), j) for j in granted)


def carry_unchecked(store_dir: Path, job: Any, copied: Any) -> None:
    """Hold *copied* as unchecked too when *job* is: a save that writes the copy in the
    job's place then signs it no more than it would the job."""
    with _unchecked_guard:
        held = _unchecked_jobs.get(str(store_dir))
        if held is not None and held.get(id(job)) is job:
            held[id(copied)] = copied


@contextmanager
def _vouch_lock(store_dir: Path, *, wait: bool = True) -> Iterator[bool]:
    """Serialize every read-modify-write of the vouch file. Yields whether it is held.

    Always the innermost lock: nothing takes the store lock while holding it, so it
    cannot deadlock with :func:`~kiro_crew.cron_service.store.cron_store_lock`. With
    ``wait=False`` it tries once and yields False when busy. Raises
    :class:`_LockUnavailable` when the lock cannot be opened (one a root-run command
    left behind): the record is never written without the lock.
    """
    from kiro_crew import platform_compat
    from kiro_crew.owner_only_files import mkdirs_owner_only

    stack = ExitStack()
    try:
        mkdirs_owner_only(vouch_dir(store_dir))
        fd = stack.enter_context(platform_compat.open_lock_file(vouch_dir(store_dir) / _LOCK_FILE))
    except OSError as exc:
        stack.close()
        # Text, not the exception: a kept log record would hold the save's frames, and with
        # them the jobs it wrote, which stay withheld while they live (_unchecked_jobs).
        logger.warning("cron auto vouch: cannot open %s (%s)", _LOCK_FILE, str(exc))
        raise _LockUnavailable(f"cannot open the vouch lock: {exc}") from exc
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECS
    with stack:
        while not platform_compat.try_acquire_lock(fd, exclusive=True):
            if not wait:
                yield False
                return
            if time.monotonic() >= deadline:
                raise CronStoreBusy("the cron approval record is busy; try again")
            time.sleep(_LOCK_POLL_SECS)
        try:
            yield True
        finally:
            platform_compat.release_lock(fd)


def vouch_digest(store_dir: Path) -> bytes:
    """A digest of the vouch file's bytes, for the store's change check. Never raises."""
    try:
        raw = _vouch_path(store_dir).read_bytes()
    except FileNotFoundError:
        return b"missing"
    except OSError:
        return b"unreadable"
    return hashlib.blake2b(raw, digest_size=16).digest()


def _read_vouched(store_dir: Path) -> set[str] | None:
    """The vouched MACs; None when no vouch file exists yet.

    Raises :class:`_CannotJudge` when the file exists but cannot be read.
    """
    record = _read_record(store_dir)
    return None if record is None else record[0]


def _read_record(store_dir: Path) -> tuple[set[str], set[str]] | None:
    """The vouched MACs and the pending ones; None when no vouch file exists yet.

    A pending MAC belongs to a record a save replaced but has not yet dropped (the
    save stopped between writing the store and pruning). A store record with a
    pending MAC cannot be judged: it is either the store a failed save kept, or an
    older record put back. Raises :class:`_CannotJudge` when the file is unreadable.
    """
    path = _vouch_path(store_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _CannotJudge(f"{path} is unreadable: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError:
        return set(), set()
    if not isinstance(data, dict):
        return set(), set()

    def strings(key: str) -> set[str]:
        value = data.get(key)
        return {m for m in value if isinstance(m, str)} if isinstance(value, list) else set()

    return strings("macs"), strings("pending")


def _write_vouched(store_dir: Path, macs: Iterable[str], pending: Iterable[str] = ()) -> None:
    from kiro_crew.atomic_write import atomic_write, fsync_dir
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(vouch_dir(store_dir))
    record: dict[str, Any] = {"version": 1, "macs": sorted(set(macs))}
    if pending:
        record["pending"] = sorted(set(pending))
    body = json.dumps(record)
    atomic_write(_vouch_path(store_dir), body, fsync=True, mode=0o600)
    baseline = vouch_dir(store_dir) / _BASELINE_FILE
    if not baseline.exists():
        atomic_write(baseline, "1\n", fsync=True, mode=0o600)
    # The renames and any new directory entries must be durable before the store is
    # written: a crash that kept the store but lost this record would drop the owner's
    # auto. Best effort, like the store's own directory sync.
    for directory in (vouch_dir(store_dir), vouch_dir(store_dir).parent):
        fsync_dir(directory, best_effort=True)


def ensure_baseline(store_dir: Path) -> None:
    """Record an empty vouch for a store that does not exist yet. Host only; never raises.

    So the first job with auto written later, by any writer, is not trusted on
    first use: only the upgrade of a store that existed before vouching is.
    """
    if _inside_sandbox():
        return
    try:
        # Tried once: a constructor never waits here, and the next load tries again.
        with _vouch_lock(store_dir, wait=False) as held:
            if held and _read_vouched(store_dir) is None:
                _write_vouched(store_dir, ())
    except Exception:  # noqa: BLE001 - the next load or save tries again
        logger.warning("cron auto vouch: could not record the empty baseline", exc_info=True)


def _document_of(document: str | bytes) -> Any:
    try:
        return json.loads(document)
    except ValueError:
        return None


def _jobs_of(data: Any) -> list[Any]:
    records = data.get("jobs") if isinstance(data, dict) else None
    return records if isinstance(records, list) else []


def _granted_macs(key: bytes, records: Iterable[Any], context: _Context) -> set[str]:
    return {_mac(key, r, context) for r in records if _granted(r)}


def _pending_hit(
    key: bytes, records: Iterable[Any], context: _Context, record: tuple[set[str], set[str]]
) -> bool:
    return any(_granted(r) and _mac(key, r, context) in record[1] for r in records)


def _await_pending(
    store_dir: Path, key: bytes, records: list[Any], context: _Context
) -> tuple[set[str], set[str]] | None:
    """The record once no MAC of *records* is pending; raises :class:`_CannotJudge` if
    the mark outlasts :data:`_PENDING_WAIT_SECS` (a save that stopped half way).

    A load without the store lock can read the store while another process saves it,
    so a pending hit is first taken as that save in flight. Once it is pruned, a
    record the save replaced reads as unvouched and is dropped in memory only: the
    store and the record both changed, so the next sync reloads before any save.
    While auto is withheld it answers at once.
    """
    deadline = time.monotonic() + (0.0 if auto_withheld() else _PENDING_WAIT_SECS)
    while True:
        record = _read_record(store_dir)
        if record is None or not _pending_hit(key, records, context, record):
            return record
        if time.monotonic() >= deadline:
            raise _CannotJudge("a save stopped before it dropped a replaced record")
        time.sleep(_LOCK_POLL_SECS)


def unvouched_ids(store_dir: Path, records: list[Any], document: Any) -> set[str] | None:
    """Ids of granted *records* no trusted writer vouched for. Never raises.

    With no vouch file and no baseline (the one-time upgrade of a store that existed
    before this build), vouches *records* as they are and answers none. A missing
    vouch file beside a baseline answers every granted record. Empty inside a
    sandbox. On the host, None when the record cannot be checked (unreadable, no
    signing key, a pending mark that outlasts its wait): the caller strips nothing
    and withholds auto for what it loaded, so nothing fires with auto while nothing
    is lost.
    """
    if _inside_sandbox():
        return set()
    granted = {str(r.get("id")) for r in records if _granted(r)}
    context = _context_of(document)
    stale = _stale_grants.get(str(store_dir), set())
    try:
        key = _mac_key()
        record = _read_record(store_dir)
        vouched = None if record is None else record[0]
        if record is not None and _pending_hit(key, records, context, record):
            record = _await_pending(store_dir, key, records, context)
            vouched = None if record is None else record[0]
        if vouched is None:
            with _vouch_lock(store_dir):
                vouched = _read_vouched(store_dir)
                if vouched is None:
                    if (vouch_dir(store_dir) / _BASELINE_FILE).exists():
                        return granted
                    # No build before this record could store Reads, so the one-time
                    # upgrade never vouches it: the owner turns it on again. Nor a stale one.
                    unearned = {
                        str(r.get("id"))
                        for r in records
                        if isinstance(r, dict)
                        and (
                            r.get("approval_mode") == READS or _granted(r) and _grant_of(r) in stale
                        )
                    }
                    kept = [
                        r
                        for r in records
                        if not isinstance(r, dict) or str(r.get("id")) not in unearned
                    ]
                    _write_vouched(store_dir, _granted_macs(key, kept, context))
                    return unearned
        return {
            str(r.get("id"))
            for r in records
            if _granted(r) and (_grant_of(r) in stale or _mac(key, r, context) not in vouched)
        }
    except (_CannotJudge, OSError):
        return None
    except Exception:  # noqa: BLE001 - fail closed: every grant is unvouched
        logger.warning("cron auto vouch: check failed; grants are not honoured", exc_info=True)
        return {str(r.get("id")) for r in records if _granted(r)}


def _log_stripped(ids: Iterable[str]) -> None:
    ids = sorted(ids)
    if not ids:
        return
    logger.warning(
        "Cron job(s) %s carry auto approval that Kiro Crew did not write; it is turned "
        "off until the owner turns it on again",
        ", ".join(ids),
    )
    try:
        from kiro_crew import cron as seams  # the facade holds the patched names

        seams.sel.sel().log_api_access(
            caller="cron",
            operation="cron.approval_mode",
            outcome="denied",
            source="cron",
            resources=",".join(ids),
            error="auto approval not written by Kiro Crew",
        )
    except Exception:  # noqa: BLE001 - the strip outranks its audit
        logger.debug("cron auto vouch: audit failed", exc_info=True)


def strip_unvouched_jobs(store_dir: Path, raw: bytes, jobs: list[Any]) -> list[str]:
    """Drop the grant of each loaded job whose record in *raw* is unvouched."""
    data = _document_of(raw)
    ids = unvouched_ids(store_dir, _jobs_of(data), data)
    if ids is None:
        # Kept as loaded and withheld while these job objects live (_unchecked_jobs).
        _warn_withheld()
        hold_unchecked(store_dir, jobs)
        return []
    _unchecked.pop(str(store_dir), None)  # every record was judged, as after a restart
    stripped = []
    for job in jobs:
        if job.id in ids:
            job.approval_mode = ""
            job.owner_member_id = ""
            job.owner_approval_mode = ""
            job.last_error = STRIPPED_NOTE
            stripped.append(job.id)
    _log_stripped(stripped)
    return stripped


def vouch_loaded_jobs(
    store_dir: Path,
    raw: bytes,
    jobs: list[Any],
    stripped: Iterable[str],
    unknown_fields: Any,
    *,
    deferred: bool = False,
) -> None:
    """Also vouch the form a save would write for each granted job that passed the check.

    A load can change a record in memory before any save (an older store's unzoned
    job is pinned to UTC, ``zone_default_migration``). The next writer may be
    in-sandbox, which cannot vouch, so its save of the same job must already match.
    A job is covered only when its on-disk record's MAC is in the vouch read under
    the vouch lock, in this same call, so a grant an owner update pruned meanwhile is
    never written back and nothing gains a grant. Tries the lock once: a load on the
    scheduler tick never waits for it. Never raises; does nothing inside a sandbox
    or where the vouch is unreadable.
    """
    if _inside_sandbox():
        return
    skip = set(stripped)
    kept = [j for j in jobs if j.id not in skip]
    if not kept:
        return
    try:
        from kiro_crew.cron_service.store import encode_store

        key = _mac_key()
        data = _document_of(raw)
        context = _context_of(data)
        raw_macs = {str(r.get("id")): _mac(key, r, context) for r in _jobs_of(data) if _granted(r)}
        # The context a save of these jobs carries: the current version, nothing
        # listed as following the default. A save that writes another (an upgrade
        # still waiting, *deferred*) is vouched by its own publish_store, so while
        # the upgrade waits only a saved form with a zone is vouched here: the
        # deferred save writes other metadata for an unzoned one.
        saved_data = _document_of(encode_store(kept, unknown_fields=unknown_fields))
        saved_context = _context_of(saved_data)
        saved = {
            str(r.get("id")): _mac(key, r, saved_context)
            for r in _jobs_of(saved_data)
            if _granted(r) and (_zoned(r) or not deferred)
        }
        with _vouch_lock(store_dir, wait=False) as held:
            if not held:
                return
            record = _read_record(store_dir)
            if record is None:
                return
            vouched, pending = record
            # A pending MAC is not trusted, so neither is the saved form derived from it.
            trusted = vouched - pending
            new = {
                mac
                for jid, mac in saved.items()
                if raw_macs.get(jid) in trusted and mac not in vouched
            }
            if new:
                _write_vouched(store_dir, vouched | new, pending)
    except (_CannotJudge, OSError):
        logger.info("cron auto vouch: cannot record the loaded form here")
    except Exception:  # noqa: BLE001 - a missing vouch only costs a re-enable
        logger.warning("cron auto vouch: could not record the loaded form", exc_info=True)


def strip_unvouched_records(
    store_dir: Path, document: Any, unchecked: set[str] | None = None
) -> list[str]:
    """:func:`strip_unvouched_jobs` for a writer that edits the raw *document*.

    Where the record cannot be checked, strips nothing and adds the granted ids to
    *unchecked*, for the writer to pass to its :func:`publish_store` in the same
    transaction, so that save signs none of them.
    """
    records = _jobs_of(document)
    ids = unvouched_ids(store_dir, records, document)
    if ids is None:
        granted = [str(r.get("id")) for r in records if _granted(r)]
        # A grant this load could not check is never signed by the save that follows
        # (a start-time migration's publish_store), until a load can check the record.
        _warn_withheld()
        _unchecked.setdefault(str(store_dir), set()).update(granted)
        if unchecked is not None:
            unchecked.update(granted)
        return []
    _unchecked.pop(str(store_dir), None)  # every record was judged, as after a restart
    stripped = []
    for record in records:
        if isinstance(record, dict) and str(record.get("id")) in ids:
            record["approval_mode"] = ""
            record.pop("owner_member_id", None)
            record.pop("owner_approval_mode", None)
            stripped.append(str(record.get("id")))
    _log_stripped(stripped)
    return stripped


def publish_store(
    store_dir: Path, path: Path, document: str, *, unchecked: Iterable[str] = ()
) -> bool:
    """Write *document* to the store at *path*, vouching its granted records.

    Caller holds the store lock. A save that only revokes writes the smaller record
    BEFORE the store (put back if the store write fails), so the revocation is durable
    before the save returns. A save that adds or replaces a grant first writes the old
    and new MACs together, with the replaced ones marked pending, and drops them AFTER
    the store is written. Until they are dropped, a load that finds a store record
    with a pending MAC withholds auto rather than trusting or stripping it, so neither
    a concurrent load nor a save that stopped half way (a crash, a failed prune) can
    turn on a grant the store does not hold, or turn off one that it does. A
    failed record write before the store raises :class:`VouchWriteFailed` (a
    retryable ``CronStoreBusy``) and nothing changed. Inside a sandbox, or where the
    vouch cannot be read, only the store is written. A grant in *unchecked* (what the
    caller loaded while the record could not be checked) or in :data:`_unchecked` is
    signed only when its record was already vouched and not pending. Returns False when
    it could not check the record (unreadable, a lock it cannot open, or no persisted
    signing key), so this save signed nothing it wrote.
    """
    from kiro_crew.atomic_write import atomic_write

    if _inside_sandbox():
        atomic_write(path, document, fsync=True)
        return True
    unchecked = set(unchecked) | _unchecked.get(str(store_dir), set())
    data = _document_of(document)
    records = _jobs_of(data)
    context = _context_of(data)
    stale = _stale_grants.get(str(store_dir), set())
    try:
        key = _mac_key()
        granted = [r for r in records if _granted(r) and _grant_of(r) not in stale]
        macs = {str(r.get("id")): _mac(key, r, context) for r in granted}
        with _vouch_lock(store_dir):
            record = _read_record(store_dir)
            old, pending = (None, set()) if record is None else record
            new = {
                mac
                for jid, mac in macs.items()
                if jid not in unchecked or (old is not None and mac in old and mac not in pending)
            }
            revoke_only = old is not None and new <= old
            # Most saves change no grant, so they write nothing here.
            if old is None or revoke_only and (new != old or pending):
                _write_vouched(store_dir, new)
            elif not revoke_only:
                _write_vouched(store_dir, old | new, old - new)
    except _CannotJudge as exc:
        if isinstance(exc, _LockUnavailable):
            # None fires with auto until a save with a usable lock updates the record.
            _withhold(store_dir)
        stale = stale | _grants_left_stale(path, data)
        logger.info("cron auto vouch: cannot read the vouch here; store saved unvouched")
        atomic_write(path, json.dumps(data, indent=2), fsync=True)
        _stale_grants[str(store_dir)] = stale
        return False
    except Exception as exc:  # noqa: BLE001 - nothing was written yet
        raise VouchWriteFailed() from exc
    try:
        atomic_write(path, document, fsync=True)
    except BaseException:
        if old is not None and (new != old or pending):
            try:  # the store kept its old records: put their record back
                with _vouch_lock(store_dir):
                    _write_vouched(store_dir, old, pending)
            except Exception:  # noqa: BLE001 - the store error is the one to raise
                logger.warning("cron auto vouch: could not restore the record", exc_info=True)
        raise
    if old is not None and not revoke_only:
        from kiro_crew.atomic_write import fsync_dir

        # The store's rename must be durable before the replaced MACs go: a crash
        # that lost it would bring back a record whose MAC was already dropped.
        fsync_dir(path.parent, best_effort=True)
        try:  # the store holds only `new` now: drop the MACs this save replaced
            with _vouch_lock(store_dir):
                current = _read_record(store_dir)
                if current is not None:
                    dropped = old - new
                    _write_vouched(store_dir, current[0] - dropped, current[1] - dropped)
        except Exception:  # noqa: BLE001 - the store is saved; the pending mark holds
            # The replaced MACs stay marked pending in the record, so a load that
            # finds one withholds auto, here and after a restart, until a save prunes.
            logger.warning("cron auto vouch: could not drop replaced records", exc_info=True)
            _withhold(store_dir)
            return True
    # This record vouches nothing its store does not hold, so an earlier failed save of
    # this store is made good. Jobs a load or save could not check stay held on their own.
    _auto_withheld.discard(str(store_dir))
    _stale_grants.pop(str(store_dir), None)
    return True


def _grants_left_stale(path: Path, data: dict[str, Any]) -> set[tuple[str, str]]:
    """The grants a save of *data* that cannot update the record adds, drops or changes. A job
    only a load rewrote (pinned to UTC, defaults filled in) is unchanged: *data* gets its
    record, and the zone metadata signed with it, back as the store at *path* holds them."""
    from kiro_crew.cron_service import zone_default_migration as zones
    from kiro_crew.cron_service.store import decode_store, encode_store

    disk = (_document_of(path.read_bytes()) if path.exists() else None) or {"jobs": []}
    old = {str(r.get("id")): r for r in _jobs_of(disk) if _granted(r)}
    settled = json.loads(json.dumps({**disk, "jobs": list(old.values())}))
    zones.settle_documents_before_merge(settled, {"version": zones.LOCAL_DEFAULT_STORE_VERSION})
    loaded = decode_store(json.dumps(settled).encode("utf-8"))
    assert loaded is not None  # it holds a jobs list
    saved = encode_store(loaded.jobs, unknown_fields=loaded.unknown_fields)
    forms = {r["id"]: r for r in _jobs_of(_document_of(saved))}
    records, kept = _jobs_of(data), set()
    for n, r in enumerate(records):
        if _granted(r) and (i := str(r.get("id"))) in old and r in (old[i], forms.get(i)):
            records[n] = old[i]
            kept.add(i)
    if kept and _context_of(disk)[0] and not _context_of(data)[0]:
        older = kept - _context_of(disk)[1]  # every other empty zone has the new meaning
        data["version"] = zones.DEFERRED_STORE_VERSION
        ids = [str(r.get("id")) for r in records if not _zoned(r)]
        data[zones.FOLLOWS_DEFAULT_KEY] = [i for i in ids if i not in older]
    changed = [r for r in [*old.values(), *records] if _granted(r)]
    return {_grant_of(r) for r in changed if str(r.get("id")) not in kept}


class VouchWriteFailed(CronStoreBusy):
    """The approval record could not be written and nothing was saved; retry."""

    def __init__(self) -> None:
        super().__init__("could not record cron approval settings; nothing was saved, try again")
