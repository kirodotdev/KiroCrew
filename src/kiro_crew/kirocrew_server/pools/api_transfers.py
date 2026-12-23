"""The owner's half of lease file transfers: send an upload, read a command's collected files.

Only the lease's owner with its secret (:mod:`.lease_access`), like a command: an
administrator sees a lease but neither sends files into it nor reads what it
made. The runner's half and the storage are :mod:`.transfers`.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    not_found,
)
from kiro_crew.kirocrew_server.api_openapi import wrap
from kiro_crew.kirocrew_server.pools import transfers
from kiro_crew.kirocrew_server.pools.lease_access import SECRET_PARAMETER, owned_lease
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_ACTIVE, LEASE_HELD

_LEASE_PATH = "/leases/{lease_id}"
_BINARY = {"type": "string", "format": "binary"}


async def upload_to_lease(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    lease = await owned_lease(request)
    if lease.state not in (LEASE_ACTIVE, LEASE_HELD):
        raise ApiError(
            409, "lease_not_running", "The lease is not on a runner yet; wait until it is active."
        )
    if (request.content_length or 0) > transfers.MAX_UPLOAD_BYTES:
        raise ApiError(413, "too_large", "The upload is larger than this server takes.")
    upload_id = ids.new_upload_id()
    final = transfers.upload_file(ctx, lease.id, upload_id)
    try:
        size, digest = await transfers.receive(request.content, final, transfers.MAX_UPLOAD_BYTES)
    except transfers.TooLarge:
        raise ApiError(413, "too_large", "The upload is larger than this server takes.") from None
    except OSError:
        raise ApiError(507, "storage_failed", "The server could not store the upload.") from None
    await call(ctx, transfers.prune_uploads, ctx, lease.id)
    await call(ctx, ctx.audit, member, "lease.upload", lease.id, upload_id=upload_id, size=size)
    return json_ok({"upload": {"id": upload_id, "size": size, "sha256": digest}}, created=True)


async def get_collected(request: web.Request) -> web.StreamResponse:
    ctx = ctx_of(request)
    lease = await owned_lease(request)
    exec_id = request.match_info["exec_id"]
    found = (
        await call(ctx, ctx.store.lease_exec, exec_id)
        if ids.EXEC_ID_RE.fullmatch(exec_id)
        else None
    )
    if found is None or found.lease_id != lease.id or not found.collected:
        raise not_found("collected files")
    path = transfers.collected_file(ctx, lease.id, exec_id)
    if not path.is_file():
        raise not_found("collected files")
    return web.FileResponse(
        path, headers={"Cache-Control": "no-store", "Content-Type": transfers.CONTENT_TYPE}
    )


ROUTES: list[Route] = [
    Route(
        "POST",
        _LEASE_PATH + "/uploads",
        upload_to_lease,
        "uploadToLease",
        "Send a gzip tar for a command to unpack in the lease's folder",
        description=(
            "The body is the archive itself (application/gzip). Name the answered id as"
            " upload_id on POST /leases/{id}/exec. A lease keeps its newest four."
        ),
        tag="pools",
        response=wrap(
            "upload",
            {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "size": {"type": "integer"},
                    "sha256": {"type": "string"},
                },
                "required": ["id", "size"],
            },
        ),
        status=201,
        parameters=(SECRET_PARAMETER,),
        extra={
            "requestBody": {
                "required": True,
                "content": {transfers.CONTENT_TYPE: {"schema": _BINARY}},
            }
        },
    ),
    Route(
        "GET",
        _LEASE_PATH + "/exec/{exec_id}/collected",
        get_collected,
        "getLeaseExecCollected",
        "The gzip tar of the paths a command named in collect",
        tag="pools",
        parameters=(SECRET_PARAMETER,),
        extra={
            "responses": {
                "200": {
                    "description": "The archive.",
                    "content": {transfers.CONTENT_TYPE: {"schema": _BINARY}},
                },
                "404": {"description": "No such command, or it collected nothing."},
            }
        },
    ),
]
