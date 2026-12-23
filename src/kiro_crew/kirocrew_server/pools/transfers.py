"""Files into and out of a lease's folder, one command at a time.

An agent that borrows a runner for a step (``runner_run`` on the gateway) sends
the files the step needs and brings back the ones it makes:

1. ``POST /api/v1/leases/{id}/uploads`` stores a gzip tar the lease's owner sends
   (at most :data:`MAX_UPLOAD_BYTES`) and answers its ``u-`` id. A lease keeps
   its newest :data:`UPLOADS_KEPT_PER_LEASE`.
2. ``POST /api/v1/leases/{id}/exec`` names it as ``upload_id`` and the paths to
   bring back as ``collect``. The runner fetches the upload
   (``GET /runner/v1/leases/{id}/uploads/{upload_id}``), unpacks it into the
   folder, runs the command, packs the ``collect`` paths and stores them
   (``PUT /runner/v1/leases/{id}/execs/{exec_id}/collected``, at most
   :data:`MAX_COLLECT_BYTES`) before it reports.
3. ``GET /api/v1/leases/{id}/exec/{exec_id}/collected`` hands that archive to the
   owner.

Only the runner the lease is placed on may fetch or store, and only the
lease's owner may send or read. The files live under
``<server home>/transfers/<lease id>/``, owner-only, and go with the lease.
"""

from __future__ import annotations

import contextlib
import hashlib
import posixpath
from pathlib import Path
from typing import Iterable, Optional

from aiohttp import StreamReader, web

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import error_response
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.store_execs import EXEC_QUEUED
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PLACED, RunnerLease
from kiro_crew.kirocrew_server.store import Runner
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener

TRANSFERS_DIR = "transfers"
MAX_UPLOAD_BYTES = 64 * (1 << 20)
MAX_COLLECT_BYTES = 64 * (1 << 20)
UPLOADS_KEPT_PER_LEASE = 4
MAX_COLLECT_PATHS = 64
MAX_COLLECT_PATH_CHARS = 512
CONTENT_TYPE = "application/gzip"
UPLOAD_PATH = "/runner/v1/leases/{lease_id}/uploads/{upload_id}"
COLLECTED_PATH = "/runner/v1/leases/{lease_id}/execs/{exec_id}/collected"
_CHUNK = 1 << 20


class TooLarge(Exception):
    pass


def lease_dir(ctx: ServerContext, lease_id: str) -> Path:
    if not ids.LEASE_ID_RE.fullmatch(lease_id):
        raise ValueError("not a lease id")
    return ctx.config.home / TRANSFERS_DIR / lease_id


def upload_file(ctx: ServerContext, lease_id: str, upload_id: str) -> Path:
    if not ids.UPLOAD_ID_RE.fullmatch(upload_id):
        raise ValueError("not an upload id")
    return lease_dir(ctx, lease_id) / f"{upload_id}.tgz"


def collected_file(ctx: ServerContext, lease_id: str, exec_id: str) -> Path:
    if not ids.EXEC_ID_RE.fullmatch(exec_id):
        raise ValueError("not a command id")
    return lease_dir(ctx, lease_id) / f"{exec_id}.out.tgz"


def has_upload(ctx: ServerContext, lease_id: str, upload_id: str) -> bool:
    try:
        return upload_file(ctx, lease_id, upload_id).is_file()
    except ValueError:
        return False


def collect_paths(raw: Iterable[object]) -> tuple[str, ...]:
    """The ``collect`` paths, each relative to the lease's folder; ``ValueError`` names the bad one."""
    paths: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > MAX_COLLECT_PATH_CHARS:
            raise ValueError("a path is 1 to %d characters" % MAX_COLLECT_PATH_CHARS)
        clean = posixpath.normpath(item.strip().replace("\\", "/"))
        if "\0" in clean or clean.startswith("/") or clean == ".." or clean.startswith("../"):
            raise ValueError(f"{item!r} is not a path inside the lease's folder")
        if clean not in paths:
            paths.append(clean)
    if len(paths) > MAX_COLLECT_PATHS:
        raise ValueError(f"at most {MAX_COLLECT_PATHS} paths")
    return tuple(paths)


async def receive(content: StreamReader, final: Path, cap: int) -> tuple[int, str]:
    """Stream a body to ``final`` (owner-only); its size and sha256. Raises :class:`TooLarge`."""
    mkdirs_owner_only(final.parent)
    partial = final.with_name(final.name + ".part")
    digest = hashlib.sha256()
    size = 0
    try:
        with open(partial, "wb", opener=owner_only_opener) as out:
            async for chunk in content.iter_chunked(_CHUNK):
                size += len(chunk)
                if size > cap:
                    raise TooLarge()
                digest.update(chunk)
                out.write(chunk)
        replace_with_retry(partial, final)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return size, digest.hexdigest()


def prune_uploads(ctx: ServerContext, lease_id: str) -> None:
    """Keep the newest :data:`UPLOADS_KEPT_PER_LEASE` uploads of a lease."""
    folder = lease_dir(ctx, lease_id)
    with contextlib.suppress(OSError):
        uploads = sorted(
            (p for p in folder.glob("u-*.tgz") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in uploads[UPLOADS_KEPT_PER_LEASE:]:
            old.unlink(missing_ok=True)


def remove_for_lease(ctx: ServerContext, lease_id: str) -> None:
    """Delete every file a lease sent or brought back (its lease ended)."""
    with contextlib.suppress(OSError, ValueError):
        folder = lease_dir(ctx, lease_id)
        if not folder.is_dir():
            return
        for path in folder.iterdir():
            path.unlink(missing_ok=True)
        folder.rmdir()


def _error(status: int, code: str, message: str) -> web.Response:
    return error_response(status, code, message)


class TransferRunnerApi:
    """The runner's half: fetch an upload, store a command's collected archive."""

    def __init__(self, ctx: ServerContext) -> None:
        self.ctx = ctx

    def install(self, app: web.Application) -> None:
        app.router.add_get(UPLOAD_PATH, self.download_upload)
        app.router.add_put(COLLECTED_PATH, self.store_collected)

    async def _lease(
        self, request: web.Request
    ) -> tuple[Optional[RunnerLease], Optional[web.Response]]:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        store = self.ctx.store
        runner: Optional[Runner] = None
        if scheme.lower() == "bearer" and token.strip():
            runner = await store.call(store.runner_for_token, token.strip())
        if runner is None:
            return None, _error(401, "unauthorized", "a valid runner token is required")
        lease_id = request.match_info["lease_id"]
        lease = (
            await store.call(store.runner_lease, lease_id)
            if ids.LEASE_ID_RE.fullmatch(lease_id)
            else None
        )
        if lease is None or lease.runner_id != runner.id or lease.state not in LEASE_PLACED:
            return None, _error(404, "not_found", "No such lease on this runner.")
        return lease, None

    async def download_upload(self, request: web.Request) -> web.StreamResponse:
        lease, refused = await self._lease(request)
        if lease is None:
            return refused or _error(404, "not_found", "No such lease.")
        upload_id = request.match_info["upload_id"]
        if not has_upload(self.ctx, lease.id, upload_id):
            return _error(404, "not_found", "No such upload for this lease.")
        return web.FileResponse(
            upload_file(self.ctx, lease.id, upload_id),
            headers={"Cache-Control": "no-store", "Content-Type": CONTENT_TYPE},
        )

    async def store_collected(self, request: web.Request) -> web.StreamResponse:
        lease, refused = await self._lease(request)
        if lease is None:
            return refused or _error(404, "not_found", "No such lease.")
        exec_id = request.match_info["exec_id"]
        store = self.ctx.store
        found = (
            await store.call(store.lease_exec, exec_id)
            if ids.EXEC_ID_RE.fullmatch(exec_id)
            else None
        )
        if (
            found is None
            or found.lease_id != lease.id
            or found.state != EXEC_QUEUED
            or not found.collect
            or found.collected
        ):
            return _error(404, "not_found", "No command on this lease is waiting for its files.")
        if (request.content_length or 0) > MAX_COLLECT_BYTES:
            return _error(413, "too_large", "The files are larger than this server takes.")
        final = collected_file(self.ctx, lease.id, exec_id)
        try:
            size, digest = await receive(request.content, final, MAX_COLLECT_BYTES)
        except TooLarge:
            return _error(413, "too_large", "The files are larger than this server takes.")
        except OSError:
            return _error(507, "storage_failed", "The server could not store the files.")
        if not await store.call(store.set_exec_collected, exec_id, size):
            final.unlink(missing_ok=True)
            return _error(409, "conflict", "The files were already stored.")
        return web.json_response({"size": size, "sha256": digest})


__all__ = [
    "COLLECTED_PATH",
    "CONTENT_TYPE",
    "MAX_COLLECT_BYTES",
    "MAX_COLLECT_PATHS",
    "MAX_UPLOAD_BYTES",
    "TooLarge",
    "TransferRunnerApi",
    "UPLOAD_PATH",
    "collect_paths",
    "collected_file",
    "has_upload",
    "prune_uploads",
    "receive",
    "remove_for_lease",
    "upload_file",
]
