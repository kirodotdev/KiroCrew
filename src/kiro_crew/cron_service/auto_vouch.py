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

First start of this build (no vouch file yet): the store as it is now is vouched
once, so owner-set ``auto`` jobs keep working. A vouch file planted before the leaf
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
from collections.abc import Iterable
from pathlib import Path
from typing import Any

logger = logging.getLogger("kiro_crew.cron")

#: The data-home leaf holding the vouch file. HIDDEN in every sandbox
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``), precreated before every spawn
#: (``sandbox_precreate``) and refused to agent file tools (``security.paths_lists``).
VOUCH_LEAF = "cron-vouch"
_VOUCH_FILE = "auto.json"
_MAC_LABEL = b"kirocrew-cron-auto-vouch-v1"

#: The note a stripped job carries on the Schedule page until its next run.
STRIPPED_NOTE = (
    "Auto approval was turned off: this job was changed outside Kiro Crew (a hand "
    "edit, a restore from backup, or an older version). If that was you, turn it "
    "back on: on the Schedule page, open the job, set its Approval field to "
    "Auto-approve and save; or run `kirocrew cron update <id> --approval-mode auto`."
)


class _CannotJudge(Exception):
    """This process cannot read the vouch file, so it may neither strip nor vouch."""


def _inside_sandbox() -> bool:
    from kiro_crew import sandbox_launch_mark
    from kiro_crew.sandbox_unavailable import agent_confinement_evidence

    return sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None


def _mac_key() -> bytes | None:
    try:
        from kiro_crew.dashboard.token_secret import get_persisted_secret

        return hmac.new(get_persisted_secret(), _MAC_LABEL, hashlib.sha256).digest()
    except Exception:  # noqa: BLE001 - no persisted key: fall back below
        logger.debug("cron auto vouch: no persisted signing key", exc_info=True)
        return None


def _granted(record: Any) -> bool:
    """Whether *record* carries a grant a fire could auto-approve with."""
    if not isinstance(record, dict):
        return False
    return bool(
        record.get("approval_mode") == "auto"
        or record.get("owner_member_id")
        or record.get("owner_approval_mode")
    )


def _mac(key: bytes | None, record: dict[str, Any]) -> str:
    text = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    # shortcut: with no persisted signing key the digest is unkeyed. The file is
    # still masked from every sandbox; only a file planted before the mask existed
    # could then vouch. Upgrade if hosts without a persisted key become common.
    if key is None:
        return hashlib.sha256(text).hexdigest()
    return hmac.new(key, text, hashlib.sha256).hexdigest()


def _vouch_path(store_dir: Path) -> Path:
    return store_dir / VOUCH_LEAF / _VOUCH_FILE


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


def _records_of(document: str | bytes) -> list[Any]:
    try:
        data = json.loads(document)
    except ValueError:
        return []
    records = data.get("jobs") if isinstance(data, dict) else None
    return records if isinstance(records, list) else []


def _granted_macs(key: bytes | None, records: Iterable[Any]) -> set[str]:
    return {_mac(key, r) for r in records if _granted(r)}


def unvouched_ids(store_dir: Path, records: list[Any]) -> set[str]:
    """Ids of granted *records* no trusted writer vouched for. Never raises.

    With no vouch file yet (the first start of this build), vouches *records* as
    they are and answers none. Empty inside a sandbox.
    """
    if _inside_sandbox():
        return set()
    try:
        key = _mac_key()
        vouched = _read_vouched(store_dir)
        if vouched is None:
            _write_vouched(store_dir, _granted_macs(key, records))
            return set()
        return {str(r.get("id")) for r in records if _granted(r) and _mac(key, r) not in vouched}
    except (_CannotJudge, OSError):
        # Unreadable or unwritable here: not this process's call to make.
        logger.info("cron auto vouch: cannot read the vouch here; nothing stripped")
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
    store_dir: Path, jobs: list[Any], stripped: Iterable[str], unknown_fields: Any
) -> None:
    """Also vouch the form a save would write for each granted job that passed the check.

    A load can change a record in memory before any save (an older store's unzoned
    job is pinned to UTC, ``zone_default_migration``). The next writer may be
    in-sandbox, which cannot vouch, so its save of the same job must already match.
    Only jobs whose on-disk record was vouched are covered, so nothing gains a grant.
    Never raises; does nothing inside a sandbox or where the vouch is unreadable.
    """
    if _inside_sandbox():
        return
    skip = set(stripped)
    kept = [j for j in jobs if j.id not in skip]
    try:
        from kiro_crew.cron_service.store import encode_store

        vouched = _read_vouched(store_dir)
        if vouched is None or not kept:
            return
        records = _records_of(encode_store(kept, unknown_fields=unknown_fields))
        new = _granted_macs(_mac_key(), records) - vouched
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
    Inside a sandbox, or where the vouch is unreadable, only the store is written. A vouch that cannot be written
    never fails the save: the next load then treats the grant as unvouched.
    """
    from kiro_crew.atomic_write import atomic_write

    new: set[str] | None = None
    union: set[str] = set()
    if not _inside_sandbox():
        try:
            new = _granted_macs(_mac_key(), _records_of(document))
            old = _read_vouched(store_dir)
            union = new | (old or set())
            # Most saves change no grant, so they write nothing here.
            if old is None or union != old:
                _write_vouched(store_dir, union)
        except _CannotJudge:
            logger.info("cron auto vouch: cannot read the vouch here; store saved unvouched")
            new = None
        except Exception:  # noqa: BLE001 - see the docstring
            logger.warning("cron auto vouch: could not record grants", exc_info=True)
            new = None
    atomic_write(path, document, fsync=True)
    if new is not None and union != new:
        try:
            _write_vouched(store_dir, new)
        except Exception:  # noqa: BLE001 - the union above still holds
            logger.warning("cron auto vouch: could not narrow grants", exc_info=True)
