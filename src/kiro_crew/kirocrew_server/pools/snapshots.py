"""Workspace snapshots, server side: keys, the stored ciphertext, the runner's upload route.

A pool with ``snapshots.enabled``, or whose cloud sandboxes have ``snapshot_days``,
saves an idle lease's workspace instead of throwing the disk away:

1. :func:`begin` mints a fresh 256-bit key, seals it with the server's secret box
   (the seal's context names the snapshot), records a pending snapshot and
   returns the ``lease_save`` payload. The key itself travels only in the
   claimed work item's ``secrets`` (:func:`secrets_for`).
2. The runner packs and encrypts the folder
   (:mod:`~kiro_crew.kirocrew_server.sandboxes.runner_snapshots`) and uploads it
   with ``PUT /runner/v1/snapshots/{id}``: only the runner the lease is saving
   on, only while the snapshot is pending, at most :data:`MAX_SNAPSHOT_BYTES`.
   The server hashes what it stores; it never holds the plain text.
3. Restore is ``GET /runner/v1/snapshots/{id}`` by the runner a resumed lease is
   starting on, with the key in that ``lease_start``'s secrets.

The ciphertext lives under ``<server home>/snapshots/<id>.snap``, owner-only.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import shutil
from pathlib import Path
from typing import Any, Optional

from aiohttp import web

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import error_response
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_SAVING, LEASE_STARTING, RunnerLease
from kiro_crew.kirocrew_server.pools.store_snapshots import (
    SNAPSHOT_PENDING,
    SNAPSHOT_READY,
    LeaseSnapshot,
)
from kiro_crew.kirocrew_server.secret_box import SecretBox, SecretBoxError
from kiro_crew.kirocrew_server.store import Runner
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener

SNAPSHOT_PATH = "/runner/v1/snapshots/{snapshot_id}"
SNAPSHOTS_DIR = "snapshots"
MAX_SNAPSHOT_BYTES = 20 * (1 << 30)
#: Disk an upload must leave free: the server's database is on it too.
MIN_FREE_BYTES = 1 << 30
KEY_BYTES = 32
_SEAL_CONTEXT = "lease-snapshot:"
_CHUNK = 1 << 20


def _box(ctx: ServerContext) -> SecretBox:
    from kiro_crew.kirocrew_server.settings import EXTRA_KEY

    settings = ctx.extras.get(EXTRA_KEY)
    box = getattr(settings, "box", None)
    return box if isinstance(box, SecretBox) else SecretBox.for_home(ctx.config.home)


def snapshot_dir(ctx: ServerContext) -> Path:
    return ctx.config.home / SNAPSHOTS_DIR


def snapshot_file(ctx: ServerContext, snapshot_id: str) -> Path:
    if not ids.SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ValueError("not a snapshot id")
    return snapshot_dir(ctx) / f"{snapshot_id}.snap"


def begin(ctx: ServerContext, lease: RunnerLease) -> dict[str, Any]:
    """Record a pending snapshot of ``lease``; the ``lease_save`` payload (runs under the store)."""
    snapshot_id = ids.new_snapshot_id()
    key = base64.b64encode(os.urandom(KEY_BYTES)).decode("ascii")
    sealed = _box(ctx).seal(key, _SEAL_CONTEXT + snapshot_id)
    ctx.store.create_snapshot(snapshot_id, lease.id, sealed)
    return {"lease_id": lease.id, "snapshot_id": snapshot_id}


def _key(ctx: ServerContext, snapshot: LeaseSnapshot) -> str:
    return _box(ctx).open(snapshot.key_sealed, _SEAL_CONTEXT + snapshot.id)


def secrets_for(ctx: ServerContext, payload: dict[str, Any]) -> dict[str, str]:
    """The key a claimed ``lease_save`` or restoring ``lease_start`` carries (runs under the store)."""
    snapshot_id = str(payload.get("snapshot_id") or payload.get("restore") or "")
    if not snapshot_id:
        return {}
    snapshot = ctx.store.snapshot(snapshot_id)
    if snapshot is None or snapshot.lease_id != payload.get("lease_id"):
        return {}
    try:
        return {"snapshot_key": _key(ctx, snapshot)}
    except SecretBoxError:
        return {}


def remove(ctx: ServerContext, snapshot_id: str) -> None:
    """Delete a snapshot's record and its file (runs under the store)."""
    ctx.store.delete_snapshot(snapshot_id)
    with contextlib.suppress(OSError, ValueError):
        snapshot_file(ctx, snapshot_id).unlink(missing_ok=True)


def remove_for_lease(ctx: ServerContext, lease_id: str, *, keep: str = "") -> None:
    for snapshot in ctx.store.lease_snapshots(lease_id):
        if snapshot.id != keep:
            remove(ctx, snapshot.id)


def unfinished(ctx: ServerContext, lease_id: str) -> int:
    """How many saves of the lease were begun and never stored."""
    return sum(1 for s in ctx.store.lease_snapshots(lease_id) if s.state == SNAPSHOT_PENDING)


def remove_unfinished(ctx: ServerContext, lease_id: str) -> None:
    for snapshot in ctx.store.lease_snapshots(lease_id):
        if snapshot.state == SNAPSHOT_PENDING:
            remove(ctx, snapshot.id)


def ready(ctx: ServerContext, snapshot_id: str) -> bool:
    snapshot = ctx.store.snapshot(snapshot_id) if snapshot_id else None
    return snapshot is not None and snapshot.state == SNAPSHOT_READY


def _error(status: int, code: str, message: str) -> web.Response:
    return error_response(status, code, message)


class SnapshotRunnerApi:
    """``PUT`` and ``GET /runner/v1/snapshots/{id}`` for the runner that holds the lease."""

    def __init__(self, ctx: ServerContext) -> None:
        self.ctx = ctx

    def install(self, app: web.Application) -> None:
        app.router.add_put(SNAPSHOT_PATH, self.upload)
        app.router.add_get(SNAPSHOT_PATH, self.download)

    async def _runner(self, request: web.Request) -> Optional[Runner]:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        store = self.ctx.store
        return await store.call(store.runner_for_token, token.strip())

    async def _target(
        self, request: web.Request, state: str, lease_state: str
    ) -> tuple[Optional[LeaseSnapshot], Optional[web.Response]]:
        runner = await self._runner(request)
        if runner is None:
            return None, _error(401, "unauthorized", "a valid runner token is required")
        snapshot_id = request.match_info["snapshot_id"]
        store = self.ctx.store
        snapshot = (
            await store.call(store.snapshot, snapshot_id)
            if ids.SNAPSHOT_ID_RE.fullmatch(snapshot_id)
            else None
        )
        lease = await store.call(store.runner_lease, snapshot.lease_id) if snapshot else None
        if (
            snapshot is None
            or lease is None
            or snapshot.state != state
            or lease.state != lease_state
            or lease.runner_id != runner.id
        ):
            return None, _error(404, "not_found", "No such snapshot for this runner.")
        return snapshot, None

    async def upload(self, request: web.Request) -> web.StreamResponse:
        snapshot, refused = await self._target(request, SNAPSHOT_PENDING, LEASE_SAVING)
        if refused is not None or snapshot is None:
            return refused or _error(404, "not_found", "No such snapshot.")
        if (request.content_length or 0) > MAX_SNAPSHOT_BYTES:
            return _error(413, "too_large", "The snapshot is larger than this server keeps.")
        final = snapshot_file(self.ctx, snapshot.id)
        mkdirs_owner_only(final.parent)
        free = shutil.disk_usage(final.parent).free
        if free - (request.content_length or 0) < MIN_FREE_BYTES:
            return _error(507, "storage_full", "The server has no room for the snapshot.")
        partial = final.with_suffix(".part")
        digest = hashlib.sha256()
        size = 0
        try:
            with open(partial, "wb", opener=owner_only_opener) as out:
                async for chunk in request.content.iter_chunked(_CHUNK):
                    size += len(chunk)
                    if size > MAX_SNAPSHOT_BYTES:
                        raise OverflowError
                    digest.update(chunk)
                    out.write(chunk)
            replace_with_retry(partial, final)
        except OverflowError:
            partial.unlink(missing_ok=True)
            return _error(413, "too_large", "The snapshot is larger than this server keeps.")
        except OSError:
            partial.unlink(missing_ok=True)
            return _error(507, "storage_failed", "The server could not store the snapshot.")
        store = self.ctx.store
        if not await store.call(store.finish_snapshot, snapshot.id, size, digest.hexdigest()):
            final.unlink(missing_ok=True)
            return _error(409, "conflict", "The snapshot was already stored.")
        return web.json_response({"size": size, "sha256": digest.hexdigest()})

    async def download(self, request: web.Request) -> web.StreamResponse:
        snapshot, refused = await self._target(request, SNAPSHOT_READY, LEASE_STARTING)
        if refused is not None or snapshot is None:
            return refused or _error(404, "not_found", "No such snapshot.")
        path = snapshot_file(self.ctx, snapshot.id)
        if not path.is_file():
            return _error(404, "not_found", "The snapshot's file is gone.")
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})


__all__ = [
    "MAX_SNAPSHOT_BYTES",
    "SNAPSHOT_PATH",
    "SnapshotRunnerApi",
    "begin",
    "ready",
    "remove",
    "remove_for_lease",
    "remove_unfinished",
    "secrets_for",
    "snapshot_file",
    "unfinished",
]
