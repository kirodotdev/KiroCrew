"""In-process fake of the backup API a :class:`~kiro_crew.backup_target.BackupTarget` talks to.

It implements the operations the design freezes: sets, runs with an idempotent per-install
begin, pack leases, content-addressed packs, and a commit that is a compare-and-set on the
head run. It speaks the protocol directly (no HTTP), so the same contract script runs here
and against a real server.

Shortcut: the quota sentences below carry the documented prefixes only; the exact full
sentences are pinned by the contract test that runs against the real server.
"""

from __future__ import annotations

import hashlib
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from fakefiles.fakefiles_hooks import FaultHooks, FixedClock

from kiro_crew.backup_target import (
    DAILY_QUOTA_PREFIX,
    TOTAL_QUOTA_PREFIX,
    BackupTargetError,
)

LEASE = timedelta(hours=24)
MAX_RUN = timedelta(days=14)
MAX_PACK_BYTES = 48 * 1024 * 1024
MAX_SETS = 4

DAILY_SENTENCE = DAILY_QUOTA_PREFIX + "; uploads resume after 00:00 UTC"
TOTAL_SENTENCE = TOTAL_QUOTA_PREFIX + "; free space or delete a backup set"
RATE_SENTENCE = "too many requests; slow down"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class _Run:
    run_id: str
    install_id: str
    state: str  # open | committed
    lease_until: datetime
    max_until: datetime
    base_run_id: str | None = None
    manifest: bytes | None = None
    manifest_sha256: str | None = None
    at: datetime | None = None


@dataclass
class _Set:
    set_id: str
    label: str
    install_id: str
    head_run_id: str | None = None
    runs: dict[str, _Run] = field(default_factory=dict)
    packs: dict[str, bytes] = field(default_factory=dict)
    pack_lease: dict[str, datetime] = field(default_factory=dict)


class FakeFiles:
    """One account's backup state, with the fault hooks and clock a test injects."""

    def __init__(
        self,
        *,
        hooks: FaultHooks | None = None,
        clock: FixedClock | None = None,
        total_bytes: int = 50 * 1024**3,
        daily_bytes: int = 10 * 1024**3,
    ) -> None:
        self.hooks = hooks or FaultHooks()
        self.clock = clock or FixedClock()
        self.total_bytes = total_bytes
        self.daily_bytes = daily_bytes
        self.used_today = 0
        self._day = self.clock.now().date()
        self.sets: dict[str, _Set] = {}
        self._ids = itertools.count(1)
        self._uploads: dict[str, dict[str, Any]] = {}
        #: Every successful pack PUT, in order: T8 counts these to prove a resume is small.
        self.pack_puts: list[str] = []
        #: Operation names in call order, so a test can read what a client did.
        self.calls: list[str] = []
        #: ``None`` or a refusal the next upload answers with: ``daily``, ``total`` or ``rate``.
        self.refuse_next_upload: str | None = None

    # -- helpers -----------------------------------------------------------------------
    def _new_id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids):06d}"

    def _set(self, set_id: str) -> _Set:
        found = self.sets.get(set_id)
        if found is None:
            raise BackupTargetError(404, "not_found", "no such backup set")
        return found

    def _roll_day(self) -> None:
        today = self.clock.now().date()
        if today != self._day:
            self._day, self.used_today = today, 0

    def _used_total(self) -> int:
        return sum(len(p) for s in self.sets.values() for p in s.packs.values())

    def _lease_packs(self, bset: _Set, run: _Run, shas: list[str]) -> None:
        for sha in shas:
            if sha in bset.packs:
                bset.pack_lease[sha] = run.lease_until

    # -- streaming write ---------------------------------------------------------------
    def open_write(self, name: str, **context: Any) -> Any:
        """A pack-storing target streams through the core's spool-and-upload writer."""
        from kiro_crew.backup_target_upload import PackUploadWriter

        return PackUploadWriter(self, name, **context)

    # -- sets --------------------------------------------------------------------------
    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        self.calls.append("CreateBackupSet")
        for existing in self.sets.values():
            if existing.install_id == install_id:
                return {"setId": existing.set_id, "created": False}
        if any(s.label == label for s in self.sets.values()):
            raise BackupTargetError(409, "label_in_use", "label used by another install")
        if len(self.sets) >= MAX_SETS:
            raise BackupTargetError(409, "set_limit", "at most 4 backup sets")
        bset = _Set(self._new_id("set"), label, install_id)
        self.sets[bset.set_id] = bset
        return {"setId": bset.set_id, "created": True}

    def list_sets(self) -> dict[str, Any]:
        self.calls.append("ListBackupSets")
        self._roll_day()
        return {
            "sets": [
                {
                    "setId": s.set_id,
                    "label": s.label,
                    "installId": s.install_id,
                    "headRunId": s.head_run_id,
                    "bytesReferenced": sum(len(p) for p in s.packs.values()),
                }
                for s in self.sets.values()
            ],
            "quota": {
                "totalBytes": self.total_bytes,
                "usedBytes": self._used_total(),
                "dailyBytes": self.daily_bytes,
                "usedTodayBytes": self.used_today,
            },
        }

    # -- runs --------------------------------------------------------------------------
    def begin_run(
        self,
        set_id: str,
        *,
        install_id: str,
        base_run_id: str | None = None,
        crew_version: str = "",
        format_version: int = 3,
        kind: str = "manual",
        takeover: bool = False,
    ) -> dict[str, Any]:
        self.calls.append("BeginBackupRun")
        bset = self._set(set_id)
        now = self.clock.now()
        open_runs = [r for r in bset.runs.values() if r.state == "open" and r.max_until > now]
        if bset.install_id != install_id:
            if not takeover:
                raise BackupTargetError(409, "install_mismatch", "another install owns this set")
            bset.install_id = install_id
            for other in open_runs:
                other.state = "closed"
            open_runs = []
        mine = [r for r in open_runs if r.install_id == install_id]
        if mine and not self.hooks.refuse_open_run_begin:
            run = mine[0]
            return self._begin_answer(run, resumed=True)
        if mine:
            raise BackupTargetError(409, "run_open", "a run is already open")
        run = _Run(self._new_id("run"), install_id, "open", now + LEASE, now + MAX_RUN, base_run_id)
        bset.runs[run.run_id] = run
        return self._begin_answer(run, resumed=False)

    @staticmethod
    def _begin_answer(run: _Run, *, resumed: bool) -> dict[str, Any]:
        return {
            "runId": run.run_id,
            "leaseUntil": _iso(run.lease_until),
            "maxUntil": _iso(run.max_until),
            "resumed": resumed,
        }

    def _open_run(
        self, set_id: str, run_id: str, install_id: str | None = None
    ) -> tuple[_Set, _Run]:
        bset = self._set(set_id)
        run = bset.runs.get(run_id)
        # The deadline begin_run applies when it admits a replacement: a run past its
        # max_until is not open, so it cannot be renewed, filled or committed as head.
        if run is None or run.state != "open" or run.max_until <= self.clock.now():
            raise BackupTargetError(404, "not_found", "no such open run")
        if install_id is not None and install_id != run.install_id:
            raise BackupTargetError(409, "install_mismatch", "another install owns this run")
        return bset, run

    def renew_run(self, set_id: str, run_id: str, *, install_id: str) -> dict[str, Any]:
        self.calls.append("RenewBackupRun")
        bset, run = self._open_run(set_id, run_id, install_id)
        run.lease_until = min(self.clock.now() + LEASE, run.max_until)
        for sha in list(bset.pack_lease):
            if bset.pack_lease[sha] is not None:
                bset.pack_lease[sha] = run.lease_until
        return {"leaseUntil": _iso(run.lease_until)}

    def check_packs(self, set_id: str, run_id: str, sha256: list[str]) -> dict[str, Any]:
        self.calls.append("CheckPacks")
        if len(sha256) > 1000:
            raise BackupTargetError(400, "too_many", "at most 1000 shas per call")
        bset, run = self._open_run(set_id, run_id)
        self._lease_packs(bset, run, sha256)
        return {"missing": [s for s in sha256 if s not in bset.packs]}

    # -- packs -------------------------------------------------------------------------
    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        self.calls.append("CreatePackUpload")
        bset, run = self._open_run(set_id, run_id)
        if size > MAX_PACK_BYTES:
            raise BackupTargetError(400, "too_large", "pack over 48 MiB")
        if sha256 in bset.packs:
            self._lease_packs(bset, run, [sha256])
            return {"exists": True}
        upload_id = self._new_id("upl")
        self._uploads[upload_id] = {"set": set_id, "run": run_id, "sha256": sha256, "size": size}
        return {"exists": False, "uploadId": upload_id}

    def put_upload(self, upload_id: str, data: bytes) -> None:
        self.calls.append("PutUpload")
        upload = self._uploads.get(upload_id)
        if upload is None:
            raise BackupTargetError(404, "not_found", "no such upload")
        upload["data"] = bytes(data)

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
        self.calls.append("FinalizeUpload")
        upload = self._uploads.get(upload_id)
        if upload is None or "data" not in upload:
            raise BackupTargetError(404, "not_found", "no such staged upload")
        data: bytes = upload["data"]
        self._roll_day()
        refusal, self.refuse_next_upload = self.refuse_next_upload, None
        if refusal == "daily" or (
            refusal is None and self.used_today + len(data) > self.daily_bytes
        ):
            raise BackupTargetError(429, "quota", DAILY_SENTENCE)
        if refusal == "total" or (
            refusal is None and self._used_total() + len(data) > self.total_bytes
        ):
            raise BackupTargetError(429, "quota", TOTAL_SENTENCE)
        if refusal == "rate":
            raise BackupTargetError(429, "rate", RATE_SENTENCE)
        if (
            not self.hooks.skip_sha256_check
            and hashlib.sha256(data).hexdigest() != upload["sha256"]
        ):
            raise BackupTargetError(
                400, "sha256_mismatch", "declared sha256 differs from the bytes"
            )
        bset, run = self._open_run(upload["set"], upload["run"])
        sha = hashlib.sha256(data).hexdigest() if self.hooks.skip_sha256_check else upload["sha256"]
        if sha not in bset.packs:
            bset.packs[sha] = data
            self.used_today += len(data)
            self.pack_puts.append(sha)
        self._lease_packs(bset, run, [sha])
        del self._uploads[upload_id]
        if (
            self.hooks.kill_after_n_packs is not None
            and len(self.pack_puts) >= self.hooks.kill_after_n_packs
        ):
            from fakefiles.fakefiles_hooks import SimulatedKill

            raise SimulatedKill(f"after {len(self.pack_puts)} packs")
        return {"sha256": sha}

    # -- commit and reads --------------------------------------------------------------
    def commit_run(
        self,
        set_id: str,
        run_id: str,
        *,
        manifest_sha256: str,
        manifest_upload_id: str,
        if_head: str | None,
    ) -> dict[str, Any]:
        self.calls.append("CommitBackupRun")
        bset = self._set(set_id)
        run = bset.runs.get(run_id)
        if run is not None and run.state == "committed" and run.manifest_sha256 == manifest_sha256:
            return {"runId": run_id, "headRunId": bset.head_run_id}
        bset, run = self._open_run(set_id, run_id)
        upload = self._uploads.get(manifest_upload_id)
        if upload is None or "data" not in upload:
            raise BackupTargetError(404, "not_found", "manifest upload not staged")
        manifest: bytes = upload["data"]
        if hashlib.sha256(manifest).hexdigest() != manifest_sha256:
            raise BackupTargetError(400, "sha256_mismatch", "manifest sha256 differs")
        self.hooks.crash_point("commit:before-cas")
        if bset.head_run_id != if_head:
            raise BackupTargetError(409, "head_moved", "the set head moved")
        run.state, run.manifest, run.manifest_sha256, run.at = (
            "committed",
            manifest,
            manifest_sha256,
            self.clock.now(),
        )
        bset.head_run_id = run_id
        del self._uploads[manifest_upload_id]
        return {"runId": run_id, "headRunId": run_id}

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """The manifest travels like a pack, but is not a pack: it is never offered as one."""
        self.calls.append("CreateManifestUpload")
        self._open_run(set_id, run_id)
        upload_id = self._new_id("upl")
        self._uploads[upload_id] = {"set": set_id, "run": run_id, "sha256": sha256, "size": size}
        return {"uploadId": upload_id}

    def list_runs(self, set_id: str) -> list[dict[str, Any]]:
        self.calls.append("ListBackupRuns")
        bset = self._set(set_id)
        return [
            {"runId": r.run_id, "at": _iso(r.at or r.lease_until), "bytes": len(r.manifest or b"")}
            for r in bset.runs.values()
            if r.state == "committed"
        ]

    def get_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        self.calls.append("GetBackupRun")
        run = self._set(set_id).runs.get(run_id)
        if run is None or run.manifest is None:
            raise BackupTargetError(404, "not_found", "no such committed run")
        return {"runId": run_id, "manifest": run.manifest}

    def get_pack_download(self, set_id: str, sha256: str) -> dict[str, Any]:
        self.calls.append("GetPackDownload")
        if sha256 not in self._set(set_id).packs:
            raise BackupTargetError(404, "not_found", "no such pack")
        return {"url": f"fake://{set_id}/{sha256}", "ttlSeconds": 900}

    def fetch_download(self, url: str) -> bytes:
        _, _, rest = url.partition("fake://")
        set_id, _, sha = rest.partition("/")
        return self._set(set_id).packs[sha]
