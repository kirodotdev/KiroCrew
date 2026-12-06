"""A job's ``auto`` approval and Bot owner grant count only when Kiro Crew wrote them.

``crons.json`` is read-write inside every sandbox (``sandbox_leaves``), because
in-sandbox code still reads and writes the store. So a sandboxed shell could add a
job with ``"approval_mode": "auto"`` (or edit the message of a job the owner set to
``auto``) and the scheduler would fire it with every tool call approved. The
``cron_add`` / ``cron_update`` tools and ``POST /api/crons`` refuse that; a direct
file write skipped them.

The fix keeps every writer working and changes what a fire trusts:

* Every write made OUTSIDE a sandbox (the gateway, the owner's ``kirocrew cron``
  CLI, the start-time store migrations) goes through :func:`publish_store`. It
  records a MAC of each job record that carries a grant (``auto``, or a Bot owner
  grant) in ``cron-vouch/`` beside the store. That directory is a HIDDEN leaf of
  every sandbox, so no sandboxed process can read or write it.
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
vouch file missing beside the baseline trusts no grant. A vouch file planted before the leaf
was masked carries no valid MAC (the key is the gateway's masked signing key), so
it vouches nothing.

Inside a sandbox nothing here runs: the leaf is masked there, and an in-sandbox load
must never strip and save the owner's grants. ``cli.main()`` drops
``KIROCREW_SANDBOX_ACTIVE`` before any subcommand, so the check reads what survives it:
the entry point's launch mark and the kernel/cgroup confinement evidence. A process
that cannot read the vouch file at all (a mask that refuses the read, as Seatbelt
does) cannot judge either, so it strips nothing and vouches nothing. Only the host can
read the leaf, and nothing in a sandbox can make the host's copy unreadable.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from kiro_crew.cron_service.store import CronStoreBusy

logger = logging.getLogger("kiro_crew.cron")

#: The data-home leaf holding the vouch file. HIDDEN in every sandbox
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``), precreated before every spawn
#: (``sandbox_precreate``) and refused to agent file tools (``security.paths_lists``).
VOUCH_LEAF = "cron-vouch"
_VOUCH_FILE = "auto.json"
#: Written with the first vouch file. A missing vouch file beside it means the vouch
#: was lost, not that this is the one-time upgrade, so no grant is trusted.
_BASELINE_FILE = "baseline"
_LOCK_FILE = ".lock"
#: Bound on waiting for another vouch writer. Each holder does one small file write.
_LOCK_TIMEOUT_SECS = 5.0
_LOCK_POLL_SECS = 0.01

#: Set by a host load that could not read the vouch file. While set, no job fires
#: with auto approval or a Bot owner grant; the stored fields are left as they are,
#: so a save never turns the owner's auto off. Cleared by the next readable load.
_auto_withheld = False

#: Per store directory, the ids of granted jobs loaded while the record could not be
#: checked. A later save does not sign them unless their record was already vouched
#: or the owner set their approval since, so a grant never checked is never signed.
_unchecked: dict[str, set[str]] = {}

#: Per store directory, MACs a failed narrowing should have dropped. The next store
#: sync (under the store lock) drops them, so a revoked grant does not stay vouched.
_pending_drop: dict[str, set[str]] = {}
_MAC_LABEL = b"kirocrew-cron-auto-vouch-v1"

#: The note a stripped job carries on the Schedule page until its next run.
STRIPPED_NOTE = (
    "Auto approval was turned off: this job was changed outside Kiro Crew (a hand "
    "edit, a restore from backup, or an older version). If that was you, turn it "
    "back on: on the Schedule page, open the job, set its Approval field to "
    "Auto-approve and save; or run `kirocrew cron update <id> --approval-mode auto`."
)


#: The note an auto job carries while the host cannot read its approval record.
WITHHELD_NOTE = (
    "Auto approval is paused: Kiro Crew cannot read its approval record "
    "(cron-vouch/auto.json in the data home). Make that file readable by the user "
    "Kiro Crew runs as, then restart. A job that runs or is changed while it is "
    "paused needs auto approval turned on again afterwards."
)


def withheld_note(job: Any) -> str | None:
    """:data:`WITHHELD_NOTE` when *job* has a grant this host cannot check now.

    Added where jobs are shown, never saved: the record stays as it was.
    """
    if not _auto_withheld:
        return None
    return WITHHELD_NOTE if job.approval_mode == "auto" or job.owner_member_id else None


def baseline_missing(store_dir: Path) -> bool:
    """Whether no empty baseline was recorded yet (cheap: two stats)."""
    leaf = store_dir / VOUCH_LEAF
    return not (leaf / _BASELINE_FILE).exists() and not (leaf / _VOUCH_FILE).exists()


class _CannotJudge(Exception):
    """This process cannot read the vouch file, so it may neither strip nor vouch."""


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
        record.get("approval_mode") == "auto"
        or record.get("owner_member_id")
        or record.get("owner_approval_mode")
    )


def _mac(key: bytes, record: dict[str, Any]) -> str:
    text = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(key, text, hashlib.sha256).hexdigest()


def _vouch_path(store_dir: Path) -> Path:
    return store_dir / VOUCH_LEAF / _VOUCH_FILE


def auto_withheld() -> bool:
    """Whether the last host load could not read the vouch, so auto must not fire."""
    return _auto_withheld


def _set_withheld(value: bool) -> None:
    global _auto_withheld
    if value and not _auto_withheld:
        logger.warning("cron auto vouch: unreadable; jobs fire without auto approval")
    _auto_withheld = value


@contextmanager
def _vouch_lock(store_dir: Path, *, wait: bool = True) -> Iterator[bool]:
    """Serialize every read-modify-write of the vouch file. Yields whether it is held.

    Always the innermost lock: nothing takes the store lock while holding it, so it
    cannot deadlock with :func:`~kiro_crew.cron_service.store.cron_store_lock`. With
    ``wait=False`` it tries once and yields False when busy.
    """
    from kiro_crew import platform_compat
    from kiro_crew.owner_only_files import mkdirs_owner_only

    stack = ExitStack()
    try:
        mkdirs_owner_only(store_dir / VOUCH_LEAF)
        fd = stack.enter_context(
            platform_compat.open_lock_file(store_dir / VOUCH_LEAF / _LOCK_FILE)
        )
    except OSError as exc:
        stack.close()
        # A lock this process may not open (one a root-run command left behind) does
        # not stop a host that can read the record: go on unlocked, once warned. A
        # record it cannot read either is one it cannot judge (raised by the read).
        _read_vouched(store_dir)
        logger.warning("cron auto vouch: cannot open %s (%s); writing unlocked", _LOCK_FILE, exc)
        yield True
        return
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


def _read_vouched(store_dir: Path) -> set[str] | None:
    """The vouched MACs; None when no vouch file exists yet.

    Raises :class:`_CannotJudge` when the file exists but cannot be read.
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
        macs = data.get("macs") if isinstance(data, dict) else None
        return {m for m in macs if isinstance(m, str)} if isinstance(macs, list) else set()
    except ValueError:
        return set()


def _write_vouched(store_dir: Path, macs: Iterable[str]) -> None:
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(store_dir / VOUCH_LEAF)
    body = json.dumps({"version": 1, "macs": sorted(set(macs))})
    atomic_write(_vouch_path(store_dir), body, fsync=True, mode=0o600)
    baseline = store_dir / VOUCH_LEAF / _BASELINE_FILE
    if not baseline.exists():
        atomic_write(baseline, "1\n", fsync=True, mode=0o600)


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


def _records_of(document: str | bytes) -> list[Any]:
    try:
        data = json.loads(document)
    except ValueError:
        return []
    records = data.get("jobs") if isinstance(data, dict) else None
    return records if isinstance(records, list) else []


def _granted_macs(key: bytes, records: Iterable[Any]) -> set[str]:
    return {_mac(key, r) for r in records if _granted(r)}


def unvouched_ids(store_dir: Path, records: list[Any]) -> set[str]:
    """Ids of granted *records* no trusted writer vouched for. Never raises.

    With no vouch file and no baseline (the one-time upgrade of a store that existed
    before this build), vouches *records* as they are and answers none. A missing
    vouch file beside a baseline answers every granted record. Empty inside a
    sandbox. On the host, an unreadable vouch answers none but sets
    :func:`auto_withheld`, so nothing fires with auto while nothing is lost.
    """
    if _inside_sandbox():
        return set()
    granted = {str(r.get("id")) for r in records if _granted(r)}
    try:
        key = _mac_key()
        vouched = _read_vouched(store_dir)
        if vouched is None:
            with _vouch_lock(store_dir):
                vouched = _read_vouched(store_dir)
                if vouched is None:
                    if (store_dir / VOUCH_LEAF / _BASELINE_FILE).exists():
                        _set_withheld(False)
                        return granted
                    _write_vouched(store_dir, _granted_macs(key, records))
                    _set_withheld(False)
                    return set()
        _set_withheld(False)
        return {str(r.get("id")) for r in records if _granted(r) and _mac(key, r) not in vouched}
    except (_CannotJudge, OSError):
        _set_withheld(True)
        return set()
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
    ids = unvouched_ids(store_dir, _records_of(raw))
    if _auto_withheld:
        _unchecked[str(store_dir)] = {
            j.id for j in jobs if j.approval_mode == "auto" or j.owner_member_id
        }
    else:
        _unchecked.pop(str(store_dir), None)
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
    store_dir: Path, raw: bytes, jobs: list[Any], stripped: Iterable[str], unknown_fields: Any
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
        raw_macs = {str(r.get("id")): _mac(key, r) for r in _records_of(raw) if _granted(r)}
        saved = {
            str(r.get("id")): _mac(key, r)
            for r in _records_of(encode_store(kept, unknown_fields=unknown_fields))
            if _granted(r)
        }
        with _vouch_lock(store_dir, wait=False) as held:
            if not held:
                return
            vouched = _read_vouched(store_dir)
            if vouched is None:
                return
            new = {
                mac
                for jid, mac in saved.items()
                if raw_macs.get(jid) in vouched and mac not in vouched
            }
            if new:
                _write_vouched(store_dir, vouched | new)
    except (_CannotJudge, OSError):
        logger.info("cron auto vouch: cannot record the loaded form here")
    except Exception:  # noqa: BLE001 - a missing vouch only costs a re-enable
        logger.warning("cron auto vouch: could not record the loaded form", exc_info=True)


def strip_unvouched_records(store_dir: Path, records: list[Any]) -> list[str]:
    """:func:`strip_unvouched_jobs` for a writer that edits the raw records."""
    ids = unvouched_ids(store_dir, records)
    stripped = []
    for record in records:
        if isinstance(record, dict) and str(record.get("id")) in ids:
            record["approval_mode"] = ""
            record.pop("owner_member_id", None)
            record.pop("owner_approval_mode", None)
            stripped.append(str(record.get("id")))
    _log_stripped(stripped)
    return stripped


def publish_store(store_dir: Path, path: Path, document: str) -> None:
    """Write *document* to the store at *path*, vouching its granted records.

    The vouch is written BEFORE the store (old and new MACs), so a reader that sees
    the new store already finds it vouched, then narrowed to the new MACs, so an
    older version of a record cannot be put back. Caller holds the store lock.
    Inside a sandbox, or where the vouch is unreadable, only the store is written.
    A vouch write that fails before the store write raises :class:`VouchWriteFailed`
    (a retryable ``CronStoreBusy``) and nothing changed. A failed narrowing after it
    is logged and the save succeeds (a retried add would duplicate the job); the
    next store sync drops the MACs it left (:func:`retry_pending_drop`). A grant
    loaded while the record could not be checked is signed only when its record was
    already vouched or the owner set its approval since (:func:`mark_checked`).
    """
    from kiro_crew.atomic_write import atomic_write

    if _inside_sandbox():
        atomic_write(path, document, fsync=True)
        return
    unchecked = _unchecked.get(str(store_dir), set())
    try:
        key = _mac_key()
        macs = {str(r.get("id")): _mac(key, r) for r in _records_of(document) if _granted(r)}
        with _vouch_lock(store_dir):
            old = _read_vouched(store_dir)
            new = {
                mac
                for jid, mac in macs.items()
                if jid not in unchecked or (old is not None and mac in old)
            }
            union = new | (old or set())
            # Most saves change no grant, so they write nothing here.
            if old is None or union != old:
                _write_vouched(store_dir, union)
    except _CannotJudge:
        logger.info("cron auto vouch: cannot read the vouch here; store saved unvouched")
        atomic_write(path, document, fsync=True)
        return
    except Exception as exc:  # noqa: BLE001 - nothing was written yet
        raise VouchWriteFailed() from exc
    atomic_write(path, document, fsync=True)
    if union == new:
        _pending_drop.pop(str(store_dir), None)
        return
    try:
        with _vouch_lock(store_dir):
            _write_vouched(store_dir, new)
        _pending_drop.pop(str(store_dir), None)
    except Exception:  # noqa: BLE001 - the save landed; the drop is retried
        # shortcut: a revoked grant stays vouched until the next store sync drops it
        # (seconds), or until a later save if this process exits first.
        _pending_drop.setdefault(str(store_dir), set()).update(union - new)
        logger.error("cron auto vouch: could not narrow the record; retrying", exc_info=True)


def mark_checked(job_id: str) -> None:
    """The owner set *job_id*'s approval through Kiro Crew: its grant may be signed."""
    for ids in _unchecked.values():
        ids.discard(job_id)


def retry_pending_drop(store_dir: Path) -> None:
    """Drop the MACs a failed narrowing left vouched. Never raises.

    Caller holds the store lock, so no save sits between its two record writes;
    tries the vouch lock once.
    """
    drop = _pending_drop.get(str(store_dir))
    if not drop or _inside_sandbox():
        return
    try:
        with _vouch_lock(store_dir, wait=False) as held:
            if not held:
                return
            vouched = _read_vouched(store_dir)
            if vouched is not None and vouched & drop:
                _write_vouched(store_dir, vouched - drop)
        _pending_drop.pop(str(store_dir), None)
    except Exception:  # noqa: BLE001 - the next sync tries again
        logger.error("cron auto vouch: could not narrow the record; retrying", exc_info=True)


class VouchWriteFailed(CronStoreBusy):
    """The approval record could not be written and nothing was saved; retry."""

    def __init__(self) -> None:
        super().__init__("could not record cron approval settings; nothing was saved, try again")
