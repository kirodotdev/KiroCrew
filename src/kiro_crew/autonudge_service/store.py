"""``autonudge.json`` and ``autonudge.quarantine.json``: the durable store's state and protocol.

:class:`LoopStore` owns everything about the store that is not a live loop: the two
paths, whether the last load could vet the store at all, the rows held aside in the
sidecar and the rows the loader could not parse, the disk-only cycle-claim markers,
the stop-record baseline of the last committed store, the removals whose durable
write has not landed yet, and the gateway-owned digest record of every committed row.
It writes a payload atomically (temp file, fsync, sidecar first, digest superset,
rename as the commit point, stop record under the commit lock, directory sync,
sidecar and digest compaction) and builds every payload's ``loops`` list so no writer
can omit a held or unparsed row.

:class:`~kiro_crew.autonudge.AutoNudgeService` composes one ``LoopStore`` and keeps the
entry points callers and tests patch (``_write_state``, ``_save``, ``_serialize_state``,
``_serialized_loops``). The loader that decides what each stored row MEANS is bound on the
service from :mod:`kiro_crew.autonudge_service.store_loader`, which vets and scrubs every row
at the trust boundary; it reads and records through this store.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from kiro_crew import autonudge_stop_log, platform_compat
from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.autonudge_service.model import AutoNudgeStoreUnvetted, NudgeLoop
from kiro_crew.metrics import monitor_loops as monitor_loop_metrics
from kiro_crew.monitoring.models import monitor_state_from_dict, monitor_state_to_dict
from kiro_crew.owner_only_files import ensure_directory, owner_only_opener_for

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


_NUDGES_FILE = "autonudge.json"
# A build predating the ``quarantined`` key writes only ``autonudge.json``, so an
# embedded copy dies with its next wholesale write; a sidecar it never opens survives.
_QUARANTINE_FILE = "autonudge.quarantine.json"
# The digest of every row the gateway committed, and its last committed copy of each loop's
# row (the seal ``row_seal`` restores a changed row from), under ``.vault/``: the store itself
# is agent-writable, and a sandboxed process can neither read nor write this directory.
_ROW_DIGESTS_FILE = "autonudge-row-digests.json"
_STORE_VERSION = 1
# How long each rename of a save (sidecar, digest record, store) waits out a Windows handle
# on either path. The default retry gives up after about 0.45 s and refuses the save.
_REPLACE_BUDGET_SECONDS = 2.0


def row_digest(row: Any) -> str:
    """SHA-256 of one stored row in a canonical JSON form.

    Taken over the row as JSON reads it back, on both sides, so the value a write records
    is the value the next load computes from the same bytes.
    """
    canonical = json.dumps(row, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _quarantine_row_key(row: dict) -> str:
    """Stable identity for a held-aside row, for de-duplicating an additive write.

    The WHOLE serialized row, never just ``id``: two held rows can share an id while
    differing in content, and collapsing those drops the copy an operator repaired --
    which a failed main-store replacement then loses permanently.
    """
    return json.dumps(row, sort_keys=True, default=repr)


def _monitor_reads(row: dict) -> bool:
    """Whether *row* has no monitor, or one this build parses."""
    if "monitor" not in row:
        return True
    try:
        monitor_state_from_dict(row["monitor"])
    except Exception:
        return False
    return True


def _seals_of(rows: list) -> dict[str, dict]:
    """Each row with a string id, by its digest: the copies a record seals.

    A row whose monitor does not parse is kept on disk for repair but never sealed:
    restoring it would undo the owner's repair.
    """
    return {
        row_digest(row): row
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and _monitor_reads(row)
    }


# What ``_read_record`` returns for a record that is not there: a present ``null`` is a
# malformed record, which verifies nothing, never a missing one, which adopts.
_NO_RECORD = object()


def _rows_or_empty(value: Any) -> list:
    """Return ``value`` if it is a list, else ``[]``.

    ``data.get(key, [])`` yields the default only when the key is ABSENT, so a
    hand-edited store carrying ``"loops": null`` returns ``None`` and every
    iteration or unpack of it raises ``TypeError`` uncaught during startup.
    """
    return value if isinstance(value, list) else []


def _where_windows_makes_it(path: str) -> str:
    r"""Where Windows makes the file when ``path``, a symlink to no file, is opened to write.

    Windows has rules of its own for a junction, a ``..`` and a last slash on the way, so it
    is asked: it makes an empty file there and removes it at the close, also when this
    process is killed. No other start reads that file: Windows refuses the open as it does
    for a file in use. The answer has the ``\\?\`` form, which has no limit of 260 characters.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_TEMPORARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        place = os.path.realpath(path)
    finally:
        os.close(fd)
    if place.startswith("\\\\?\\"):
        return place
    return "\\\\?\\UNC" + place[1:] if place.startswith("\\\\") else "\\\\?\\" + place


def _seed_store(path: Path) -> bool:
    """Create the empty store at ``path`` whole, or leave no store there.

    Returns whether this call made the store. The seed goes to a fresh name beside the
    store, is synced, and is moved into place, so a write the disk cuts short leaves no
    file for the next start to misread. The move is a link on POSIX and a rename on
    Windows, and neither replaces a store another start made first: that one is kept.
    Where the link fails for another reason, as on a filesystem with no hard links, the
    move renames behind an existence check instead, which replaces a store another start
    makes between the check and the rename.

    A ``path`` that is a symlink stays one here: the store is made the same way where it
    points. Where the store's own open refuses a symlink, in the data home except on Windows,
    this raises as that open does and never reads where the symlink points.
    """
    # Imported here, not at the top: that module loads a SQLite driver, and importing
    # this store loads none.
    from kiro_crew.sqlite_quarantine import move_without_overwrite

    opener = owner_only_opener_for(path)
    target = os.fspath(path)
    # Followed as text: a Path drops the last slash of a link that names a folder.
    while os.path.islink(target):
        if opener is not None and hasattr(os, "O_NOFOLLOW"):
            # The store's own open refuses a link here, so none is followed.
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), target)
        if platform_compat.IS_WINDOWS:
            try:
                target = _where_windows_makes_it(target)
            except FileExistsError:
                # A store has come, or another start asks: the caller looks at ``path`` again.
                return False
            break
        # This open creates no file. It raises on a link loop.
        with contextlib.suppress(FileNotFoundError):
            open(target, "rb+").close()
        try:
            target = os.path.join(os.path.dirname(target), os.readlink(target))
        except OSError:
            # The link has gone: the caller looks at ``path`` again.
            return False
    # Short, to fit wherever autonudge.json does: Windows limits the length of a path.
    tmp = Path(os.path.dirname(target), f".{secrets.token_urlsafe(6)}.tmp")
    # Before the try: a file that already has this name is not this call's to remove.
    fh = open(tmp, "x", encoding="utf-8", opener=opener)
    try:
        with fh:
            fh.write(json.dumps({"version": _STORE_VERSION, "loops": []}))
            fh.flush()
            os.fsync(fh.fileno())
        move_without_overwrite(tmp, Path(target))
        return True
    except FileExistsError:
        # Another start made the store first; that one is read.
        with contextlib.suppress(OSError):
            tmp.unlink()
        return False
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


@contextmanager
def _locked_file(path: Path, mode: str) -> Iterator[Any]:
    # Owner-only in the data home (the store and its sidecar lock), like the
    # mkstemp-written commits that replace it.
    ensure_directory(path.parent)
    made = False
    if "r" in mode and not path.exists():
        made = _seed_store(path)
        # A link can take the name, or leave it, while the first seed is being made.
        if not made and not path.exists():
            made = _seed_store(path)
    # "r" -> "r+": Windows msvcrt.locking requires WRITE access on the fd — a
    # read-only handle fails with EACCES, which platform_compat.file_lock
    # swallows (best-effort), silently degrading the reader's lock to a no-op
    # and letting a concurrent _save race the read (same fix as
    # apps/bridges_mcp_config.py:_mcp_lock). The shared/exclusive decision keys off the
    # ORIGINAL mode so a reader still requests a shared lock.
    exclusive = "w" in mode or "+" in mode
    if mode == "r":
        mode = "r+"
    try:
        fh = open(path, mode, encoding="utf-8", opener=owner_only_opener_for(path))
    except FileNotFoundError as exc:
        if made or not platform_compat.IS_WINDOWS or not path.is_symlink():
            raise
        # The file another start asks Windows with was here a moment ago. Raised as the error
        # that file gives while it is there, which the loader waits out before it looks again.
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path)) from exc
    with fh:
        with platform_compat.file_lock(fh.fileno(), exclusive=exclusive):
            yield fh


class LoopStore:
    """The durable store of one data home: its state and its file protocol.

    Composed once by :class:`~kiro_crew.autonudge.AutoNudgeService`. Everything here is
    either on disk or about disk: the live loops themselves stay on the service and are
    passed in to :meth:`serialized_loops`, with the service's own row serializer.
    """

    def __init__(self, base_dir: Path) -> None:
        self.path = base_dir / _NUDGES_FILE
        self.quarantine_path = base_dir / _QUARANTINE_FILE
        self.row_digests_path = base_dir / ".vault" / _ROW_DIGESTS_FILE
        # Counts commits under ``commit_lock``, so only the newest one compacts the digest
        # record: an older write finishing late would drop the rows of its successor.
        self._commits = 0
        # Stop record (see autonudge_stop_log): the loops ACTIVE in the last store this
        # instance committed or loaded, and the reason a REMOVAL in flight gives for
        # the row it is deleting. ``commit_lock`` spans the rename and the diff so
        # commit order and diff order are one order; only worker threads take it.
        # ``stop_notes`` holds an entry only while its removal's write is in flight
        # and is touched with single dict operations, so the event loop never waits.
        self.committed_active: dict[str, dict[str, Any]] = {}
        self.stop_notes: dict[str, tuple[str, str]] = {}
        self.commit_lock = threading.Lock()
        # Rows withheld from the live map but preserved on disk for repair. Kept off
        # every egress path because ADDRESSING_FIELDS are exempt from the scrub.
        self.quarantined: list[dict] = []
        # Whole-row keys THIS instance enumerated from the sidecar at load. Compaction may
        # remove only these: a row it never saw belongs to a writer it cannot account for.
        self.sidecar_seen: set[str] = set()
        # Rows ``_load`` could not parse, kept VERBATIM so a rewrite round-trips them:
        # skipping a row must not delete the entry the operator was warned to repair.
        self.unparsed_rows: list[Any] = []
        # Persisted but rolled back in memory for the delivery window, so another
        # writer snapshotting mid-turn records the claim rather than erasing it.
        self.delivering_claim: dict[str, tuple[int, float]] = {}
        #: loop id -> the claimed cycle that loaded unresolved, awaiting a
        #: deliberate re-activation to settle it.
        self.unreconciled_claim: dict[str, int] = {}
        #: loop ids whose claim is held for a turn the fire path reported did NOT go out,
        #: so reactivation retries the release rather than charging the reader for it.
        self.undelivered_claim: set[str] = set()
        # Depth, not a flag: the sidecar lock is taken on nested paths within one process.
        self._sidecar_lock_depth = 0
        # Loop ids removed from memory whose durable state write has not yet
        # succeeded. A caller may retry remove(id) after the first write fails;
        # an arbitrary unknown id remains a no-op.
        self.pending_removals: set[str] = set()
        # Set when ``_load`` could not vet the store at all, so an empty map means
        # "could not vet" rather than "empty" and every persist raises, never deletes.
        self.load_refused: bool = False

    def serialized_loops(
        self,
        loops: Mapping[str, NudgeLoop],
        serialize: Callable[[NudgeLoop], dict[str, Any]],
        *,
        replace: dict[str, NudgeLoop] | None = None,
        skip: set[str] | None = None,
        extra: list[NudgeLoop] | None = None,
    ) -> list[Any]:
        """Build EVERY store payload's ``loops`` list, so no writer can omit a row.

        Two classes of row are invisible in ``_loops`` and were dropped by any builder that
        walked it directly -- which the monitor paths did, replacing the whole store:

        * a row ``_load`` could not PARSE, held verbatim in ``unparsed_rows``;
        * a cycle CLAIM persisted before a turn went out and rolled back in memory for the
          delivery window, which a concurrent write would otherwise erase.
        """
        rows: list[Any] = []
        for candidate in list(loops.values()) + list(extra or []):
            if skip and candidate.id in skip:
                continue
            row = serialize((replace or {}).get(candidate.id, candidate))
            claimed = self.delivering_claim.get(candidate.id)
            if claimed is not None:
                # BESIDE the spent count, never inside it: a restart must be able to tell a
                # claimed-but-undelivered cycle from a spent one. Disk-only, so no client sees it.
                row["inflight_cycle"], row["last_fire_ts"] = claimed
            elif candidate.id in self.unreconciled_claim:
                # Carried from an earlier run: dropping it here would leave the next restart
                # with no marker at all, and re-activation would then replay that turn.
                row["inflight_cycle"] = self.unreconciled_claim[candidate.id]
            if candidate.id in self.undelivered_claim and "inflight_cycle" in row:
                # Disk-only, like the claim it qualifies: without it a restart cannot tell a
                # turn that never went out from one whose delivery is merely unknown.
                row["inflight_undelivered"] = True
            rows.append(row)
        return rows + list(self.unparsed_rows)

    @staticmethod
    def serialize_loop(loop: NudgeLoop) -> dict[str, Any]:
        payload = asdict(loop)
        # In-memory only: the load path re-mints it unconditionally, so a persisted
        # value could never be honoured and writing one would dirty a clean store.
        payload.pop("goal_token", None)
        if loop.monitor is None:
            # Preserve the legacy wire shape instead of eagerly migrating every
            # record the next time an unrelated loop is saved.
            payload.pop("monitor", None)
        else:
            payload["monitor"] = monitor_state_to_dict(loop.monitor)
        return payload

    def write_state(self, payload: dict) -> None:
        from kiro_crew import autonudge as seams  # read at call time: the facade imports us

        # Atomic write (temp file in the same dir, fsync, replace) so readers never see
        # a partial file. replace_with_retry waits _REPLACE_BUDGET_SECONDS while a
        # Windows indexer / AV holds the temp file. Blocking: async callers use an executor.
        # Refuse rather than report success: callers roll back on any exception, and a
        # false success confirms a row that vanishes on restart.
        if self.load_refused:
            raise AutoNudgeStoreUnvetted(
                "refusing to persist -- the last load could not vet the store, so the "
                "in-memory list is empty for that reason rather than because the store "
                "is empty. Fix the store entry or the host's credential policy and "
                "restart; the file on disk is untouched."
            )
        ensure_directory(self.path.parent)
        text = json.dumps(payload, indent=2)
        # Digested from the text this write commits, read back as ``_load`` will read it.
        rows = _rows_or_empty(json.loads(text).get("loops"))
        digests = frozenset(row_digest(row) for row in rows)
        # A row the loader could not parse is kept on disk but never sealed: restoring
        # it would keep an owner's repair of that row from loading.
        unparsed = {row_digest(row) for row in self.unparsed_rows}
        seals = {d: r for d, r in _seals_of(rows).items() if d not in unparsed}
        fd, tmp_path = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            # BEFORE the main store lands: if this raises, the file on disk is still the
            # old consistent one rather than a new one whose rows have no durable copy.
            self._write_quarantine_sidecar()
            with self.commit_lock:
                # Also BEFORE the rename, and as a superset, so a crash leaves a record that
                # verifies either store. A record that cannot be written refuses the save:
                # a committed row without a digest would load stopped at the next start.
                superset = (self.read_row_digests() or frozenset()) | digests
                # Old and new copies side by side, like the digests: a loop with two
                # recorded copies is not restored, since which one committed is unknown.
                sealed_superset = {**self.read_row_seals(), **seals}
                self._write_row_digests(superset, sealed_superset)
                seams.replace_with_retry(tmp_path, self.path, budget_s=_REPLACE_BUDGET_SECONDS)
                self._commits += 1
                commit = self._commits
                self._record_stops_committed(payload)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise
        # The rename is the COMMIT POINT, so nothing past it may raise: the caller rolls
        # its loop back on an exception while disk KEEPS the change.
        try:
            seams.fsync_dir(self.path.parent)
        except OSError:
            # Compaction DELETES rows and its durability rests on this sync, so an
            # unsynced store keeps the superset exactly as a failed compaction does.
            logger.warning(
                "autonudge: could not sync the store directory after a committed write; "
                "the write STANDS and the quarantine superset is kept uncompacted",
                exc_info=True,
            )
            return
        # Non-fatal for the same reason. Compaction drops only rows this write observed,
        # so a failure leaves a superset that the next successful write retries.
        try:
            self._compact_quarantine_sidecar()
        except Exception:
            logger.warning(
                "autonudge: could not compact the quarantine sidecar after a committed "
                "store write; the durable copy is kept and the next write retries",
                exc_info=True,
            )
        # Non-fatal too: a record left a superset still verifies every committed row.
        try:
            with self.commit_lock:
                if commit == self._commits and (
                    superset != digests or sealed_superset.keys() != seals.keys()
                ):
                    self._write_row_digests(digests, seals)
        except Exception:
            logger.warning(
                "autonudge: could not compact the row digest record after a committed "
                "store write; the superset is kept and the next write retries",
                exc_info=True,
            )

    def _read_record(self) -> Any:
        """The digest record as JSON reads it, ``_NO_RECORD`` when absent, ``{}`` unreadable."""
        try:
            return json.loads(read_bytes_with_retry(self.row_digests_path).decode("utf-8"))
        except FileNotFoundError:
            return _NO_RECORD
        except (OSError, ValueError):
            logger.warning(
                "autonudge: the row digest record at %s is unreadable; no stored row verifies",
                self.row_digests_path,
                exc_info=True,
            )
            return {}

    def read_row_digests(self) -> frozenset[str] | None:
        """The digests of the rows the gateway committed, or ``None`` with no record yet.

        An unreadable or malformed record reads as EMPTY, never as absent: absent adopts
        the store's rows, and that must not be reachable by damaging the record.
        """
        raw = self._read_record()
        if raw is _NO_RECORD:
            return None
        digests = raw.get("digests") if isinstance(raw, dict) else None
        if not isinstance(digests, list) or not all(isinstance(d, str) for d in digests):
            logger.warning(
                "autonudge: the row digest record at %s is malformed; no stored row verifies",
                self.row_digests_path,
            )
            return frozenset()
        return frozenset(digests)

    def read_row_seals(self) -> dict[str, dict]:
        """The rows the gateway committed, by digest; empty with none readable.

        A record from a build before the seal, or one an older build rewrote, has none, so
        a changed row then loads stopped as it did before.
        """
        raw = self._read_record()
        rows = raw.get("rows") if isinstance(raw, dict) else None
        if not isinstance(rows, dict):
            return {}
        return {
            digest: row
            for digest, row in rows.items()
            if isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and row_digest(row) == digest
        }

    def seal_verified_rows(self, rows: list) -> None:
        """Seal *rows*, which the last load verified and parsed, beside the seals kept.

        A start whose record has no copy of them (no record yet, or one a build before
        the seal wrote) takes them, so a row an older build later rewrites already has a
        copy to restore. Re-read under the commit lock, and only a row the record still
        verifies is added, so a save that landed since keeps its own digests and copies.
        A record that cannot be written is left as it is; the next save writes it.
        """
        try:
            with self.commit_lock:
                recorded = self.read_row_digests()
                if not recorded:
                    return
                seals = self.read_row_seals()
                added = {d: r for d, r in _seals_of(rows).items() if d in recorded}
                if added.keys() - seals.keys():
                    self._write_row_digests(recorded, {**seals, **added})
        except OSError:
            logger.warning(
                "autonudge: could not seal the store's rows at %s; the next save retries",
                self.row_digests_path,
                exc_info=True,
            )

    def adopt_row_digests(self, rows: list) -> frozenset[str]:
        """Record *rows* as committed: the first load on a build that keeps the record.

        A record that cannot be written leaves it absent, so the next save writes it.
        """
        digests = frozenset(row_digest(row) for row in rows)
        try:
            # No copies yet: the load seals the rows it parses (``seal_verified_rows``).
            self._write_row_digests(digests, {})
        except OSError:
            logger.warning(
                "autonudge: could not record the store's rows at %s; the next save retries",
                self.row_digests_path,
                exc_info=True,
            )
        return digests

    def _write_row_digests(self, digests: frozenset[str], seals: Mapping[str, dict]) -> None:
        """Atomically replace the digest record and its seals; raise if it is not in place."""
        from kiro_crew import autonudge as seams  # read at call time: the facade imports us

        payload = {"version": _STORE_VERSION, "digests": sorted(digests), "rows": dict(seals)}
        ensure_directory(self.row_digests_path.parent)
        fd, tmp_path = tempfile.mkstemp(dir=self.row_digests_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            seams.replace_with_retry(
                tmp_path, self.row_digests_path, budget_s=_REPLACE_BUDGET_SECONDS
            )
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise
        try:
            seams.fsync_dir(self.row_digests_path.parent)
        except OSError:
            # In place, so not a refusal: as with the store's own sync after its commit,
            # a failure here costs durability across a crash, not the write.
            logger.warning("autonudge: could not sync the directory of %s", self.row_digests_path)

    def _record_stops_committed(self, payload: dict) -> None:
        """Log and record every loop this just-committed store stopped or started.

        Runs under ``commit_lock`` right after the rename. The commit already
        stands, so nothing here may raise: a failed record costs the record, never
        the write. Starts are counted here too, from the same baseline, so the two
        counters are one diff read in two directions (see
        :meth:`_record_starts_committed`).
        """
        rows = payload.get("loops") or []
        try:
            records = autonudge_stop_log.stop_records(self.committed_active, rows, self.stop_notes)
            outcomes = monitor_loop_metrics.monitor_outcomes(rows) if records else {}
            for record in records:
                autonudge_stop_log.log_record(record)
                autonudge_stop_log.append_record(self.path.parent, record)
                # Counted from the SAME record as the log line, so exactly once: a
                # record exists only for a loop active at the last commit and not
                # now, whichever path stopped it. The free-text reason is mapped to a
                # closed value and never sent as itself; a monitor row's outcome
                # rides along for provider reason codes the closed set lacks.
                monitor_loop_metrics.record_loop_stopped(
                    record, outcomes.get(str(record.get("loop_id") or ""))
                )
        except Exception:  # noqa: BLE001 - the store write already committed
            logger.warning("AutoNudge: could not record a loop stop", exc_info=True)
        finally:
            # Reseeded even when recording failed: a baseline left stale would make
            # every later commit fail the same way and report nothing again.
            try:
                current = autonudge_stop_log.active_summaries(rows)
            except Exception:  # noqa: BLE001 - see above
                current = {}
            self._record_starts_committed(current)
            self.committed_active = current

    def _record_starts_committed(self, current: Mapping[str, Mapping[str, Any]]) -> None:
        """Count every loop this commit made active that the last one did not hold.

        The mirror of the stop diff, over the same baseline: a start is an id active
        in *current* and absent from ``committed_active``. Every activation passes
        through ``write_state``, so new paths are counted and a re-save counts nothing.

        ``_load`` seeds the baseline with rows active on disk, so a restart counts no
        start; a row resumed from the torn-deactivation shape counts once when first
        written active. Unparsed rows are skipped: outside the baseline, they would
        add a start per boot that no stop matches.
        """
        try:
            unparsed = {
                str(row["id"])
                for row in self.unparsed_rows
                if isinstance(row, Mapping) and row.get("id")
            }
            for loop_id, summary in current.items():
                if loop_id in self.committed_active or loop_id in unparsed:
                    continue
                monitor_loop_metrics.record_loop_started(summary)
        except Exception:  # noqa: BLE001 - the store write already committed
            logger.warning("AutoNudge: could not record a loop start", exc_info=True)

    def read_quarantine_sidecar(self) -> list:
        """Read held-aside rows from the sidecar, tolerating absence but not corruption.

        A missing file reads as "nothing held aside". Unparseable content must not read
        as ``[]``: the next write would ``_drop_quarantine_sidecar`` and unlink the only
        copy of refused rows. So it refuses every persist with ``AutoNudgeStoreUnvetted``
        and moves the file to ``.corrupt-<ts>``, so a restart recovers and the bytes stay.

        ``_load`` then ARMS NOTHING: a cycle that cannot persist its counter would
        re-fire past its cycle cap after a restart.
        """
        try:
            # Copied inside the try: a sidecar nested deeper than ``deepcopy`` follows still
            # parses, and the copy ``_load`` takes of each row would raise out of ``start()``.
            raw = deepcopy(json.loads(self.quarantine_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return []
        except (OSError, ValueError, RecursionError):  # RecursionError: nested too deep
            logger.warning(
                "autonudge: quarantine sidecar at %s is unreadable; refusing writes so "
                "it is not replaced or unlinked before it can be recovered",
                self.quarantine_path,
            )
            self._refuse_writes_and_preserve_sidecar()
            return []
        # Not a startup failure on its own -- `raw.get` would raise AttributeError straight
        # out of `_load` -- but it is still an unreadable copy, so writes stay refused.
        if not isinstance(raw, dict):
            logger.warning(
                "autonudge: quarantine sidecar at %s is not an object (%s); refusing "
                "writes so it is not replaced or unlinked",
                self.quarantine_path,
                type(raw).__name__,
            )
            self._refuse_writes_and_preserve_sidecar()
            return []
        # A non-list `quarantined` refuses writes instead of reading as []: an empty list
        # reads as "nothing is held aside" and lets the next persist unlink the only copy.
        if "quarantined" in raw and not isinstance(raw["quarantined"], list):
            logger.warning(
                "autonudge: quarantine sidecar at %s has a non-list `quarantined` (%s); "
                "refusing writes so it is not replaced or unlinked",
                self.quarantine_path,
                type(raw["quarantined"]).__name__,
            )
            self._refuse_writes_and_preserve_sidecar()
            return []
        # ABSENT is not EMPTY: `raw.get` answers a dict with no `quarantined` key with None,
        # which read as "nothing held aside" and let the next persist unlink the only copy.
        if "quarantined" not in raw:
            logger.warning(
                "autonudge: quarantine sidecar at %s has no `quarantined` key; refusing "
                "writes so it is not replaced or unlinked",
                self.quarantine_path,
            )
            self._refuse_writes_and_preserve_sidecar()
            return []
        rows = raw["quarantined"]
        # FILTERING a non-dict member would silently shrink the held-aside set and let the
        # load proceed, so an unreadable member refuses the store exactly as a bad file does.
        if any(not isinstance(row, dict) for row in rows):
            logger.warning(
                "autonudge: quarantine sidecar at %s holds a non-object entry; refusing "
                "writes so it is not replaced or unlinked",
                self.quarantine_path,
            )
            self._refuse_writes_and_preserve_sidecar()
            return []
        return rows

    def _drop_quarantine_sidecar(self) -> None:
        """Remove the sidecar once no rows remain -- ONLY after the main store landed.

        Removing it is itself the deletion of a durable copy: a row repaired in the
        sidecar and dropped from ``quarantined`` exists nowhere else until the new
        store is on disk, so unlinking before a replacement that can fail would lose
        it permanently.

        """
        if self.quarantined:
            return
        with contextlib.suppress(OSError):
            self.quarantine_path.unlink()

    def _refuse_writes_and_preserve_sidecar(self) -> None:
        """Refuse persistence for THIS process, and move the unreadable file aside.

        Both halves are load-bearing. Refusing keeps the store consistent now, because
        a write would compact around rows nothing enumerated. The move-aside is what
        stops that being a permanent outage: recovery becomes a restart, not a human
        editing JSON, and the original bytes survive under a ``.corrupt-<ts>`` name.
        """
        self.load_refused = True
        self._move_aside_unreadable_sidecar()

    def _move_aside_unreadable_sidecar(self) -> None:
        """Rename an unreadable sidecar so recovery does not need a human repair.

        The bytes are PRESERVED under a ``.corrupt-<ts>`` suffix rather than unlinked --
        an operator still needs them to re-inject the held rows -- but the service can
        persist again after a restart instead of staying down until someone edits JSON.
        """
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        base = f"{self.quarantine_path.name}.corrupt-{stamp}"
        target = self.quarantine_path.with_name(base)
        try:
            with self._sidecar_transaction():
                # REVALIDATE inside the lock. Detection ran earlier and unlocked, so a peer may
                # have published a readable replacement whose rows this rename would discard.
                if self._quarantine_rows_on_disk() is not None:
                    logger.warning(
                        "autonudge: the quarantine sidecar at %s is readable again -- another "
                        "instance replaced it since detection, so it is left in place",
                        self.quarantine_path,
                    )
                    return
                self._move_aside_locked(target, base)
        except OSError:
            # The LOCK itself can be unopenable -- a directory in its place, an exhausted
            # disk -- and this runs during startup, where raising ends the process.
            logger.warning(
                "autonudge: could not take the quarantine sidecar lock at %s to move the "
                "unreadable file aside; it stays in place and writes remain refused",
                self.quarantine_path,
                exc_info=True,
            )

    def _move_aside_locked(self, target: Path, base: str) -> None:
        """Reserve a free ``.corrupt-`` name and rename the sidecar onto it."""
        # ``replace`` CLOBBERS and the stamp is second-granular, so RESERVE the name with
        # O_EXCL first -- two instances in one second would otherwise destroy these bytes.
        for _ in range(8):
            try:
                os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                break
            except FileExistsError:
                target = self.quarantine_path.with_name(f"{base}-{secrets.token_hex(4)}")
            except OSError:
                break
        try:
            self.quarantine_path.replace(target)
        except OSError:
            logger.warning(
                "autonudge: could not move the unreadable quarantine sidecar at %s "
                "aside; it stays in place and writes remain refused",
                self.quarantine_path,
                exc_info=True,
            )
            return
        logger.warning(
            "autonudge: quarantine sidecar at %s was unreadable and has been moved to "
            "%s; its held-aside rows must be re-injected from there",
            self.quarantine_path,
            target,
        )

    def _quarantine_rows_on_disk(self) -> list[dict] | None:
        """Read the sidecar's rows, or None when it cannot be enumerated."""
        try:
            raw = self.quarantine_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        # A byte that is not UTF-8 is unreadable too: raising here, inside the move-aside's
        # revalidation at startup, ends the process with the sidecar still at its name.
        except (OSError, UnicodeDecodeError):
            return None
        try:
            data = deepcopy(json.loads(raw))  # too deep to copy is unreadable, as at the first read
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None
        rows = data.get("quarantined")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return None
        return rows

    @contextmanager
    def _sidecar_transaction(self) -> Iterator[None]:
        """Hold an EXCLUSIVE cross-process lock for a sidecar read-modify-write.

        The union below is not atomic across PROCESSES: a second AutoNudge writing the
        same home can add a row between the read and the replace, and the sidecar is that
        row's only durable copy. Within one event loop the pair is synchronous so the
        intra-process race cannot happen -- this closes the inter-process one.

        Distinct from the stat bracket removed earlier: that COMPARED a snapshot identity
        and hoped nothing moved, which POSIX rename cannot make atomic. This EXCLUDES the
        other writer, so there is no window to lose a row in.

        The lock lives on a stable sentinel beside the sidecar rather than on the sidecar
        itself, which is renamed and replaced underneath. Mode ``a+`` is exclusive without
        tripping ``_locked_file``'s seed-a-store-shaped-file branch.
        """
        lock_path = self.quarantine_path.with_name(self.quarantine_path.name + ".lock")
        if self._sidecar_lock_depth:
            # RE-ENTRANT: ``flock`` is per-fd, so a second open here would block on a lock
            # this process already holds, and the nested body is already excluded by it.
            yield
            return
        with _locked_file(lock_path, "a+"):
            self._sidecar_lock_depth += 1
            try:
                yield
            finally:
                self._sidecar_lock_depth -= 1

    def _write_quarantine_sidecar(self) -> None:
        """Publish held-aside rows under the cross-process sidecar lock."""
        with self._sidecar_transaction():
            self._write_quarantine_sidecar_locked()

    def _write_quarantine_sidecar_locked(self) -> None:
        """Persist held-aside rows ADDITIVELY, before the main store replacement.

        Writing only the in-memory set SHRINKS the file whenever a row was repaired
        this pass while a sibling stayed held: if the replacement then fails, that
        repaired row is in neither the reduced sidecar nor the unchanged store. So
        union with what is already on disk, and compact once the store has landed.

        The union is not STAT-BRACKETED. That bracket was a check-then-mutate that could
        not close the window it narrowed, and it made a repair an operator saved inside
        that window destroyable. Exclusion by ``_sidecar_transaction`` replaces it.

        Callers here must NOT re-enter the lock: the flock is per-fd, so a second
        acquisition from this process on a fresh fd would block against itself.
        """
        on_disk = self._quarantine_rows_on_disk()
        if on_disk is None:
            # Fail CLOSED: returning here let the store land and the sidecar compact
            # around rows this process never enumerated, overwriting or unlinking them.
            self._refuse_writes_and_preserve_sidecar()
            raise AutoNudgeStoreUnvetted(
                f"quarantine sidecar at {self.quarantine_path} could not be read, so "
                "this write is refused; it has been moved aside for inspection"
            )
        rows = deepcopy(self.quarantined)
        seen = {_quarantine_row_key(row) for row in rows}
        for row in on_disk:
            key = _quarantine_row_key(row)
            if key not in seen:
                seen.add(key)
                rows.append(row)
        self._write_quarantine_rows(rows)

    def _compact_quarantine_sidecar(self) -> None:
        """Compact the sidecar under the cross-process sidecar lock."""
        with self._sidecar_transaction():
            self._compact_quarantine_sidecar_locked()

    def _compact_quarantine_sidecar_locked(self) -> None:
        """Reduce the sidecar to rows this write can PROVE it superseded, after the commit.

        Compacting from ``self.quarantined`` alone deletes rows this process never saw. The
        cross-process lock does not help: it SERIALIZES writers, so a peer's row is already
        durably on disk and simply absent from this instance's memory, which is stale rather
        than racing. An empty local set then unlinked the file and took the peer's only
        durable copy with it.

        So the licence to remove a row is having ENUMERATED it at load and not holding
        it. Absence from ``sidecar_seen`` means another writer owns it, and it is kept. The
        file is dropped only when nothing survives that test.

        Called with the lock ALREADY held, so neither the read nor the drop re-enters it.
        """
        on_disk = self._quarantine_rows_on_disk()
        if on_disk is None:
            # Cannot enumerate: keeping the superset is the whole point of the file.
            return
        held = {_quarantine_row_key(row) for row in self.quarantined}
        keep = [
            row
            for row in on_disk
            if _quarantine_row_key(row) in held or _quarantine_row_key(row) not in self.sidecar_seen
        ]
        if not keep:
            self._drop_quarantine_sidecar()
            return
        self._write_quarantine_rows(keep)

    def _write_quarantine_rows(self, rows: list[dict]) -> None:
        """Atomically write exactly ``rows``. Never REMOVES the file -- see the drop half.

        Written from a single sink so EVERY caller is correct by construction rather
        than each having to remember the atomicity and never-unlink invariants.
        """
        from kiro_crew import autonudge as seams  # read at call time: the facade imports us

        if not rows:
            return
        payload = {"version": _STORE_VERSION, "quarantined": rows}
        ensure_directory(self.quarantine_path.parent)
        fd, tmp_path = tempfile.mkstemp(dir=self.quarantine_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            seams.replace_with_retry(
                tmp_path, self.quarantine_path, budget_s=_REPLACE_BUDGET_SECONDS
            )
            # Fsyncing the bytes leaves the RENAME unflushed, so a crash could drop
            # these rows from the only place still holding them.
            seams.fsync_dir(self.quarantine_path.parent)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise
