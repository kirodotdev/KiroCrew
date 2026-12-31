"""``POST /v1/files`` and ``DELETE /v1/files/{file_id}``: files a caller uploads for
its own turns.

The machine owner may call both, and so may an app credential whose grant holds
``responses:write``; ``owner_route`` judges an app credential by the route's row in
``crew_api_scopes.ROUTES`` before the handler runs. The files are kept by
:mod:`crew_api_file_records`.

What an upload may be (the Crew API spec, ``POST /v1/files``):

- An image: png, jpeg, webp or gif, decided by the bytes' signature
  (:func:`kiro_crew.messaging.raster.sniff_raster_mime`), never by the name. At most
  :data:`IMAGE_MAX_BYTES`, the largest picture the gateway sends to an agent.
- A text file: txt, md, csv or json by its name, valid UTF-8. At most
  :data:`TEXT_MAX_BYTES`, the input limit of one turn.
- Anything else, SVG and PDF included, is ``422 capability_unavailable``.

Those are an app's rules. The machine owner's upload can also go with a chat message
(``crew_api_chat_files``), so it follows the dashboard's attach button
(``file_api/uploads.py``): any type, at most ``dashboard.upload_max_mb``, and a known binary
extension whose bytes are of another type is ``422 capability_unavailable``.

A file belongs to its uploader: any other caller, the owner for an app's file
included, gets ``404 not_found``. No route returns a file's bytes. The filename is
kept as metadata. It never becomes a path here; a message that attaches the file names its copy
after it (``crew_api_chat_files``). Each upload and each delete writes
one audit row with the grant, the file id, its size and its type, never the filename
or the content.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from pathlib import Path
from typing import Final

from aiohttp import BodyPartReader, web
from aiohttp.http_exceptions import BadHttpMessage

from kiro_crew import platform_compat
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.crew_api_auth import route_refusal_now
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_file_records import (
    STORE_KEY,
    FileStore,
    StorageFull,
    as_file,
    is_file_id,
)
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import SWEEP_EVERY_SECS
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.openai_compat import _MAX_PROMPT_BYTES
from kiro_crew.dashboard.upload_limits import upload_max_bytes
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/files"
ITEM_PATH: Final = "/v1/files/{file_id}"
UPLOAD_KEY: Final = ("POST", PATH)
DELETE_KEY: Final = ("DELETE", ITEM_PATH)
UPLOAD_OPERATION: Final = "crew_api.files.create"
DELETE_OPERATION: Final = "crew_api.files.delete"

#: The largest image: the largest picture the gateway sends to an agent
#: (``acp.prompt_blocks.MAX_IMAGE_BYTES``, which a test pins this to).
IMAGE_MAX_BYTES: Final = 10 * 1024 * 1024
#: The largest text file, the input limit one turn already has.
TEXT_MAX_BYTES: Final = _MAX_PROMPT_BYTES
IMAGE_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
#: A text file's type, by its name's extension.
TEXT_TYPES: Final = {
    "txt": "text/plain",
    "md": "text/markdown",
    "csv": "text/csv",
    "json": "application/json",
}
#: The type of a file whose type is not known.
_UNKNOWN_TYPE: Final = "application/octet-stream"
PURPOSE: Final = "user_data"
#: The longest filename kept; a longer one keeps its end, extension included.
FILENAME_MAX: Final = 255
#: Room for the boundaries, the part headers and ``purpose`` around the largest file.
_MULTIPART_ROOM: Final = 64 * 1024
BODY_MAX: Final = IMAGE_MAX_BYTES + _MULTIPART_ROOM
#: The longest ``purpose`` value read; one read chunk at most is held.
_PURPOSE_MAX: Final = 64
#: One read of a part. aiohttp needs a chunk longer than the boundary.
_CHUNK: Final = 64 * 1024
#: How long after start the first sweep waits.
FIRST_SWEEP_AFTER_SECS: Final = 5 * 60


class _Refusal(Exception):
    """The request is refused with this status, code and message."""

    def __init__(self, status: int, code: str, message: str, param: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.param = param


def store(app: web.Application) -> FileStore:
    """The gateway's :class:`FileStore`, made on first use."""
    found = app.get(STORE_KEY)
    if isinstance(found, FileStore):
        return found
    made = FileStore()
    app[STORE_KEY] = made
    return made


async def _audit(request: web.Request, operation: str, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never a filename."""
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", operation)


async def _refused(
    request: web.Request, operation: str, grant: str | None, refusal: _Refusal
) -> web.Response:
    await _audit(request, operation, f"grant={grant or '-'} status={refusal.status}", refusal.code)
    response = contract_error(refusal.status, refusal.code, str(refusal), request_id_for(request))
    if refusal.param and isinstance(response.body, (bytes, bytearray)):
        body = json.loads(response.body)
        body["error"]["param"] = refusal.param
        response.body = json.dumps(body).encode()
    return response


def _kept_name(raw: str | None) -> str:
    """The filename kept for *raw*: its last path part, without control characters,
    at most :data:`FILENAME_MAX` characters. Metadata only, never a path."""
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    # Cc: control characters; Cf: format characters such as bidi overrides.
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf")).strip()
    if name in ("", ".", ".."):
        name = "file"
    return name[-FILENAME_MAX:]


def _extension(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    return ext.lower() if dot and stem else ""


async def _read_purpose(part: BodyPartReader) -> str:
    raw = b""
    while chunk := await part.read_chunk(_CHUNK):
        raw += chunk
        if len(raw) > _PURPOSE_MAX:
            raise _Refusal(400, "invalid_request", "purpose must be user_data", "purpose")
    return raw.decode("utf-8", "replace")


async def _read_file(part: BodyPartReader, filename: str) -> tuple[bytes, str]:
    """The part's bytes and their type. Raises :class:`_Refusal` as soon as the type
    is refused or the bytes pass their type's limit, before the rest is read."""
    data = bytearray()
    while len(data) < SNIFF_BYTES and (chunk := await part.read_chunk(_CHUNK)):
        data += chunk
    if not data:
        raise _Refusal(400, "invalid_request", "the file is empty", "file")
    sniffed = sniff_raster_mime(bytes(data[:SNIFF_BYTES]))
    if sniffed in IMAGE_TYPES:
        mime, limit = str(sniffed), IMAGE_MAX_BYTES
    elif _extension(filename) in TEXT_TYPES:
        mime, limit = TEXT_TYPES[_extension(filename)], TEXT_MAX_BYTES
    else:
        raise _Refusal(
            422,
            "capability_unavailable",
            "a file must be a png, jpeg, webp or gif image, or a txt, md, csv or json text file",
            "file",
        )
    while len(data) <= limit and (chunk := await part.read_chunk(_CHUNK)):
        data += chunk
    if len(data) > limit:
        raise _Refusal(413, "payload_too_large", f"a {mime} file may be at most {limit} bytes")
    if mime not in IMAGE_TYPES:
        try:
            bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            raise _Refusal(
                422, "capability_unavailable", "a text file must be UTF-8", "file"
            ) from None
    return bytes(data), mime


def _on_disk(filename: str) -> str:
    """*filename* as the file system will name it: Windows drops trailing dots."""
    if platform_compat.IS_WINDOWS:
        return filename.rstrip(".") or "upload"
    return filename


def _owner_suffix(filename: str) -> str:
    """*filename*'s suffix as the dashboard's upload reads it: a bare ``.png`` is a .png."""
    return Path("_" + _on_disk(filename)).suffix


async def _read_owner_file(part: BodyPartReader, filename: str, limit: int) -> tuple[bytes, str]:
    """:func:`_read_file` for the machine owner, by the rules of the dashboard's upload.

    shortcut: the bytes are held in memory, as the dashboard holds every upload that is not
    video or audio, so the dashboard's larger limit for a video is not served; upgrade by
    streaming to the store when an owner needs one here.
    """
    from kiro_crew.dashboard.handlers.files import (
        _RASTER_EXT_MIME,
        _content_matches_ext,
        _resolve_raster_ext,
    )

    data = bytearray()
    while len(data) < SNIFF_BYTES and (chunk := await part.read_chunk(_CHUNK)):
        data += chunk
    if not data:
        raise _Refusal(400, "invalid_request", "the file is empty", "file")
    head, suffix = bytes(data[:SNIFF_BYTES]), _owner_suffix(filename).lower()
    # A picture under another picture's suffix passes, as it does there.
    matches = (
        _resolve_raster_ext(suffix, head) is not None
        if suffix in _RASTER_EXT_MIME
        else _content_matches_ext(suffix, head)
    )
    if not matches:
        raise _Refusal(
            422,
            "capability_unavailable",
            f"the file's content does not match its type: {suffix}",
            "file",
        )
    while len(data) <= limit and (chunk := await part.read_chunk(_CHUNK)):
        data += chunk
    if len(data) > limit:
        raise _Refusal(413, "payload_too_large", f"a file may be at most {limit} bytes")
    whole = await asyncio.to_thread(bytes, data)
    return whole, await asyncio.to_thread(_owner_mime, whole, filename)


def picture_mime(data: bytes, filename: str) -> str | None:
    """The picture type of the owner's file, by its bytes. A bitmap's signature is only the
    letters ``BM``, which text can start with, so it counts under a picture's name alone."""
    from kiro_crew.dashboard.handlers.files import _RASTER_EXT_MIME

    sniffed = sniff_raster_mime(data[:SNIFF_BYTES])
    named = _owner_suffix(filename).lower() in _RASTER_EXT_MIME
    return sniffed if sniffed in IMAGE_TYPES or named else None


def _owner_mime(data: bytes, filename: str) -> str:
    """The type kept for the owner's file: a picture's by its bytes, else by its name. Text
    that is not UTF-8 is not called text, so no ``input_file`` part takes it."""
    if (picture := picture_mime(data, filename)) is not None:
        return picture
    guessed, encoding = mimetypes.guess_type(filename)
    # A compressed file is not of the type it unpacks to.
    mime = TEXT_TYPES.get(_extension(filename)) or (None if encoding else guessed)
    if mime is None:
        return _UNKNOWN_TYPE
    if mime.startswith(("text/", "application/json")):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return _UNKNOWN_TYPE
    return mime


async def _parts(request: web.Request, owner_limit: int | None = None) -> tuple[bytes, str, str]:
    """The file, its type and its kept filename from the multipart body. *owner_limit* is
    the largest file of the machine owner, ``None`` for an app."""
    body_max = BODY_MAX if owner_limit is None else owner_limit + _MULTIPART_ROOM
    if request.content_type != "multipart/form-data":
        raise _Refusal(400, "invalid_request", "the body must be multipart/form-data")
    if request.content_length is not None and request.content_length > body_max:
        raise _Refusal(413, "payload_too_large", "the body is too large")
    try:
        reader = await request.multipart()
    except (AssertionError, KeyError, ValueError):
        raise _Refusal(400, "invalid_request", "the body must be multipart/form-data") from None
    found: tuple[bytes, str, str] | None = None
    purpose: str | None = None
    try:
        while (part := await reader.next()) is not None:
            if not isinstance(part, BodyPartReader):
                raise _Refusal(400, "invalid_request", "a part may not be multipart itself")
            if part.name == "purpose" and purpose is None:
                purpose = await _read_purpose(part)
            elif part.name == "file" and found is None:
                filename = _kept_name(part.filename)
                if owner_limit is None:
                    data, mime = await _read_file(part, filename)
                else:
                    data, mime = await _read_owner_file(part, filename, owner_limit)
                found = (data, mime, filename)
            elif part.name in ("file", "purpose"):
                raise _Refusal(400, "invalid_request", f"send one {part.name}", part.name)
            else:
                raise _Refusal(
                    400,
                    "invalid_request",
                    "the body takes file and purpose only",
                    str(part.name or ""),
                )
    except (AssertionError, ValueError, BadHttpMessage, RuntimeError):
        # aiohttp's answer to a body that is not well-formed multipart: a missing
        # closing boundary is ValueError("Reading after EOF"), a bad part header is a
        # BadHttpMessage (LineTooLong, InvalidHeader), a long `_charset_` part and a
        # connection closed mid-body are RuntimeError, and its reader also asserts on
        # a part's state, as handlers/_shared_request_body.open_multipart notes.
        raise _Refusal(400, "invalid_request", "the multipart body is malformed") from None
    if found is None:
        raise _Refusal(400, "invalid_request", "file is required", "file")
    if purpose != PURPOSE:
        raise _Refusal(400, "invalid_request", "purpose must be user_data", "purpose")
    return found


async def _caller_grant(
    request: web.Request, operation: str
) -> tuple[str | None, web.Response | None]:
    """The caller's grant id (``None``: the owner), or the refusal of a caller that is
    neither a verified app credential nor the machine owner."""
    credential = request.get(CREDENTIAL_KEY)
    if credential is not None:
        return str(credential.grant_id), None
    return None, await _host_owner_refusal(request, operation)


async def _upload(request: web.Request) -> web.StreamResponse:
    grant, denied = await _caller_grant(request, UPLOAD_OPERATION)
    if denied is not None:
        return denied
    # Off the loop: the setting is read from the config file.
    owner_limit = await asyncio.to_thread(upload_max_bytes) if grant is None else None
    try:
        data, mime, filename = await _parts(request, owner_limit)
    except _Refusal as refusal:
        return await _refused(request, UPLOAD_OPERATION, grant, refusal)
    # The parts arrive at the caller's pace: judged again before the file is kept.
    denied = await route_refusal_now(request, UPLOAD_KEY)
    if denied is not None:
        return denied
    # Off the loop: the owner's file can be as large as the dashboard's upload setting.
    digest = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
    asked = {"filename": filename, "purpose": PURPOSE, "sha256": digest}
    # After the checks above, so they answer a retry as they answer any request.
    return await idempotency.run_once(
        request, asked, lambda: _stored(request, grant, data, mime, filename, digest)
    )


async def _stored(
    request: web.Request, grant: str | None, data: bytes, mime: str, filename: str, digest: str
) -> web.Response:
    files = store(request.app)
    try:
        record = await asyncio.to_thread(
            files.save,
            data,
            filename=filename,
            mime_type=mime,
            purpose=PURPOSE,
            sha256=digest,
            grant=grant,
        )
    except StorageFull:
        return await _refused(
            request,
            UPLOAD_OPERATION,
            grant,
            _Refusal(
                403,
                "file_storage_full",
                "this grant keeps as many file bytes as it may; delete a file to make room",
            ),
        )
    except (OSError, ValueError):
        logger.warning("Crew API file could not be stored")
        return await _refused(
            request,
            UPLOAD_OPERATION,
            grant,
            _Refusal(503, "instance_unavailable", "the file could not be stored"),
        )
    await _audit(
        request,
        UPLOAD_OPERATION,
        f"grant={grant or '-'} file={record['id']} bytes={record['bytes']} mime={mime}",
    )
    return web.json_response(as_file(record), status=201)


async def _delete(request: web.Request) -> web.StreamResponse:
    grant, denied = await _caller_grant(request, DELETE_OPERATION)
    if denied is not None:
        return denied
    file_id = request.match_info["file_id"]
    try:
        deleted = is_file_id(file_id) and await asyncio.to_thread(
            store(request.app).delete, file_id, grant
        )
    except OSError:
        return await _refused(
            request,
            DELETE_OPERATION,
            grant,
            _Refusal(503, "instance_unavailable", "the files are unavailable"),
        )
    if not deleted:
        # Another caller's file and an unknown id answer alike.
        return await _refused(
            request, DELETE_OPERATION, grant, _Refusal(404, "not_found", "no such file")
        )
    await _audit(request, DELETE_OPERATION, f"grant={grant or '-'} file={file_id}")
    return web.json_response({"id": file_id, "object": "file.deleted", "deleted": True})


def _live_grants() -> Collection[str] | None:
    """The grants that still work, or ``None`` when they cannot be read. File IO."""
    from kiro_crew.dashboard import local_authorization as la

    try:
        return la.gateway_local_authorization().live_grants()
    except Exception:
        logger.warning("Crew API file sweep could not read the grants")
        return None


async def _sweep_forever(
    app: web.Application, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> None:
    files = store(app)
    # Not at boot: the first pass waits, so a start does no work that grows with
    # the files kept; a gateway that restarts often still sweeps.
    await sleep(FIRST_SWEEP_AFTER_SECS)
    while True:
        try:
            await asyncio.to_thread(files.sweep, _live_grants)
        except Exception:
            logger.warning("Crew API file sweep failed", exc_info=True)
        await sleep(SWEEP_EVERY_SECS)


async def _sweeper(app: web.Application) -> AsyncIterator[None]:
    """Sweep the files 5 minutes after start and then once an hour, while the app runs."""
    task = asyncio.create_task(_sweep_forever(app))
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def register(app: web.Application) -> None:
    """Add both routes, the store and its hourly sweep to *app*."""
    store(app)
    app.router.add_post(PATH, api_file_upload)
    app.router.add_delete(ITEM_PATH, api_file_delete)
    app.cleanup_ctx.append(_sweeper)


#: Registered with their own keys as ``app_route``, as the Bot and artifact routes are.
api_file_upload = owner_route(_upload, UPLOAD_OPERATION, app_route=UPLOAD_KEY)
api_file_delete = owner_route(_delete, DELETE_OPERATION, app_route=DELETE_KEY)
