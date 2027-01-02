"""``files`` of ``POST /v1/crew/chats/{chat_id}/messages``: the owner's uploads
(``POST /v1/files``) attached to a message.

The agent gets them as it gets files attached in the dashboard. A picture too big for the
engine is made smaller in its copy (:func:`_fitted`). Each upload is copied into
the dashboard's own ``uploads`` folder under the name its attach button would give it, and
the copies are written into the message as the composer writes them
(``prepareSendPayload`` in ``website/src/utils/fileTokens.ts``): a picture as a leading
``![image](path)`` line, any other file as an ``[attached_file N] path`` line after the text
and in ``meta.files``. From there the dashboard's own path carries them, into a running turn
and into the queue too.

A request names files by id only, and its answers name no path. An id counts only when the
machine owner uploaded the file: an app's file, an expired, deleted or partly stored one,
and an id nobody made are one ``404 not_found``. The upload itself is only read, so a
refused message uses nothing up and one file can go with several messages.

Limits, all the dashboard's own: at most ``_MAX_UPLOAD_FILES`` files
(``handlers/files.py``), each at most ``dashboard.upload_max_mb``
(``upload_limits.upload_max_bytes``). The type was checked when the file was uploaded
(``crew_api_files``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_file_records import FileStore

logger = logging.getLogger(__name__)

#: What the composer sends as a picture (``IMG_EXT`` in ``fileTokens.ts``).
_PICTURE: Final = re.compile(r"\.(png|jpe?g|gif|webp|bmp|svg)$", re.IGNORECASE)

#: A path the composer writes bare as a picture's address (``mdImageDest`` there).
_BARE: Final = re.compile(r"[\w/.@:~-]*", re.ASCII)
#: Where the composer starts a file's line: its marker, then the path.
_MARKER: Final = re.compile(r"(?<!\S)\[attached_file ([0-9]{1,9})\] ")
_WORD: Final = re.compile(r"\S*")
#: What the composer shrinks in the browser before it uploads (``resizeImage.ts``): the
#: types, the long edge and the size. A GIF and an SVG go as they are.
_SHRINKABLE: Final = frozenset({"image/png", "image/jpeg", "image/webp", "image/bmp"})
_SHRUNK_EDGE_PX: Final = 1568
_SHRUNK_B64_BYTES: Final = 4 * (9 * 1024 * 1024 // 2) // 3  # 4.5 MiB, encoded
#: The longest suffix, in bytes, a copy keeps as a suffix.
_SUFFIX_MAX: Final = 32


class FilesRefused(Exception):
    """The files cannot go with the message: the answer's status, code and message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code

    def answer(self, request: web.Request) -> web.Response:
        return contract_error(self.status, self.code, str(self), request_id_for(request))


@dataclass
class Attached:
    """The copies made for one message."""

    paths: list[Path] = field(default_factory=list)

    def message(self, text: str) -> tuple[str, dict[str, Any]]:
        """*text* with the files in it, and the ``meta`` that goes with it."""
        names = [str(path) for path in self.paths]
        others = [name for name in names if not _PICTURE.search(name)]
        pictures = "\n".join(_picture_line(name) for name in names if _PICTURE.search(name))
        markers = [f"[attached_file {n}] {name}" for n, name in enumerate(others, 1)]
        body = "\n".join(part for part in (text if text.strip() else "", *markers) if part)
        whole = "\n\n".join(part for part in (pictures, body) if part)
        return whole, {"files": others} if others else {}

    async def drop(self) -> None:
        """Delete the copies: the message was not sent."""
        if self.paths:
            await asyncio.to_thread(_remove, self.paths)


def _picture_line(path: str) -> str:
    """The line that shows the picture at *path*, its address written as ``mdImageDest`` in
    ``fileTokens.ts`` writes it. The dashboard decodes an address only when it is wrapped, so
    every other path is."""
    from kiro_crew.chat_attachments import _encode_destination, _posix_separators

    bare = _posix_separators(path)
    if _BARE.fullmatch(bare):
        return f"![image]({_encode_destination(bare, angle_wrapped=False)})"
    escaped = bare.replace(chr(92), chr(92) * 2)
    return f"![image](<{_encode_destination(escaped, angle_wrapped=True)}>)"


def named(body: dict[str, Any]) -> list[str]:
    """The file ids *body* names. Raises ``ValueError`` with the answer's message when
    ``files`` is not a list of 1 to 20 different strings."""
    from kiro_crew.dashboard.handlers.files import _MAX_UPLOAD_FILES

    ids = body.get("files")
    # ``null`` is no list: a client can send it for a field it left empty.
    if ids is None:
        return []
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= _MAX_UPLOAD_FILES
        or not all(isinstance(one, str) for one in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError(f"files must be a list of 1 to {_MAX_UPLOAD_FILES} different file ids")
    return ids


async def attach(request: web.Request, ids: Sequence[str]) -> Attached:
    """Copy the owner's files *ids* for one message. Raises :class:`FilesRefused`, with no
    copy left, when one of them cannot go.

    shortcut: a gateway that stops between the copy and the send leaves the copy in
    ``uploads``, where the dashboard also leaves a file that was attached and never sent;
    upgrade when that folder gets a cleanup.
    """
    from kiro_crew.dashboard.crew_api_files import store

    if not ids:
        return Attached()
    copying = asyncio.ensure_future(asyncio.to_thread(_copy, store(request.app), ids))
    try:
        return Attached(await asyncio.shield(copying))
    except asyncio.CancelledError:
        # The thread runs on: wait for it, so that its copies can be removed. A copy that
        # failed has removed its own.
        (made,) = await asyncio.gather(copying, return_exceptions=True)
        if isinstance(made, list):
            await Attached(made).drop()
        raise


def without_paths(content: str, meta: object) -> str:
    """A user message as a reader outside the dashboard sees it: each file attached to it
    by its name, never by its path. A path the user typed stays as typed. Blocking: it
    scans the whole message.

    Attached is what the composer writes (``prepareSendPayload``): a picture in the leading
    ``![image](path)`` lines, an ``[attached_file N] path`` marker that ``meta.files`` backs,
    and either form wherever it points into the dashboard's ``uploads`` folder.
    """
    from kiro_crew.dashboard.chat_runner import (
        _ECHO_FILE_PREFIX,
        _ECHO_IMAGE_PREFIX,
        _local_file_name,
    )
    from kiro_crew.dashboard.handlers.files import _upload_dir
    from kiro_crew.messaging.outbound_files import iter_local_refs, strip_url_syntax
    from kiro_crew.span_rewrite import rewrite_spans

    folder = Path(os.path.normpath(_upload_dir()))

    def uploaded(path: str) -> bool:
        return Path(os.path.normpath(path)).is_relative_to(folder)

    refs = [(ref, strip_url_syntax(ref.dest)) for ref in iter_local_refs(content)]
    refs = [(ref, dest) for ref, dest in refs if os.path.isabs(dest)]
    leading = block = 0  # where the leading picture lines end, and how many they are
    for ref, _ in refs:
        if (
            ref.alt != "image"
            or ref.start != leading + bool(leading)
            or (leading and content[leading] != "\n")
        ):
            break
        leading, block = ref.end, block + 1
    # The composer ends its picture lines with a blank line, or with the message. Lines that
    # words follow are the user's own.
    if leading != len(content) and not content.startswith("\n\n", leading):
        block = 0
    edits: list[tuple[int, int, str]] = [
        (ref.start, ref.end, _ECHO_IMAGE_PREFIX + _local_file_name(dest))
        for n, (ref, dest) in enumerate(refs)
        if n < block or uploaded(dest)
    ]
    files = meta.get("files") if isinstance(meta, dict) else None
    listed = files if isinstance(files, list) else []
    for marker in _MARKER.finditer(content):
        number, start = int(marker[1]), marker.end()
        path = listed[number - 1] if 1 <= number <= len(listed) else None
        end = start + len(path) if isinstance(path, str) else start
        if not (
            isinstance(path, str)
            and path
            and content.startswith(path, start)
            and (end == len(content) or content[end].isspace())
        ):
            word = _WORD.match(content, start)
            path, end = (word[0], word.end()) if word else ("", start)
            if not (os.path.isabs(path) and uploaded(path)):
                continue
        edits.append((marker.start(), end, _ECHO_FILE_PREFIX + _local_file_name(path)))
    return rewrite_spans(content, edits)


def _copy(files: FileStore, ids: Sequence[str]) -> list[Path]:
    """One copy per id, in order. One file is in memory at a time."""
    from kiro_crew.dashboard.handlers import files as uploads
    from kiro_crew.dashboard.upload_limits import upload_max_bytes
    from kiro_crew.owner_only_files import ensure_directory

    limit = upload_max_bytes()
    made: list[Path] = []
    try:
        folder = uploads._upload_dir()
        ensure_directory(folder)
        name_max = uploads._name_max(folder)
        for file_id in ids:
            # The record first: a file past the limit is refused unread. ``None``: what the
            # machine owner uploaded, never an app's file.
            known = files.load(file_id, None)
            if known is not None and known["bytes"] > limit:
                raise FilesRefused(413, "payload_too_large", f"a file may be at most {limit} bytes")
            found = files.content(file_id, None)
            if found is None:
                raise FilesRefused(404, "not_found", "no such file")
            record, data = found
            data = _fitted(data, record["filename"])
            name = uploads._fit_stored_name(_stored_name(record, data), name_max)
            path = folder / f"{uuid.uuid4().hex}_{name}"
            made.append(path)
            uploads._write_file_restricted(path, data)
            # A full disk can take part of the bytes and report no error.
            if path.stat().st_size != len(data):
                raise OSError("the copy is not whole")
            del found, data  # one file in memory, not the last one too
    except BaseException as exc:
        _remove(made)
        if isinstance(exc, OSError):
            logger.warning("Crew API chat files not copied: %s", type(exc).__name__)
            raise FilesRefused(503, "instance_unavailable", "the files are unavailable") from None
        raise
    return made


def _fitted(data: bytes, filename: str) -> bytes:
    """*data*, or the smaller picture that goes in its place when it is over what the engine
    takes as an image. One that cannot be made smaller (damaged, too many pixels, a type
    the composer leaves alone, no image library) goes as it is, by its path. Blocking."""
    from kiro_crew.dashboard.crew_api_files import IMAGE_MAX_BYTES, picture_mime
    from kiro_crew.imaging import downscale_image_block, image_dimensions

    if len(data) <= IMAGE_MAX_BYTES:
        return data
    mime = picture_mime(data, filename)
    # No size read means no pixel count to check, so nothing is decoded.
    if mime not in _SHRINKABLE or image_dimensions(data) is None:
        return data
    smaller = downscale_image_block(
        data, mime, max_edge=_SHRUNK_EDGE_PX, max_b64_bytes=_SHRUNK_B64_BYTES
    )
    return data if smaller is None else smaller[0]


def _stored_name(record: dict[str, Any], data: bytes) -> str:
    """The name the dashboard's upload gives the file, a picture's suffix by its bytes."""
    from kiro_crew.dashboard.crew_api_files import _on_disk, _owner_suffix, picture_mime
    from kiro_crew.dashboard.handlers import files as uploads
    from kiro_crew.dashboard.handlers.files import _RASTER_EXT_MIME, _RASTER_MIME_EXT

    name = uploads._safe_upload_name(_on_disk(Path(record["filename"]).name))
    # A shortened name keeps its suffix whole, so a suffix that long would not fit a file
    # system's name limit. It names no type.
    if len(_owner_suffix(name).encode()) > _SUFFIX_MAX:
        name = name.replace(".", "_")
    suffix = _owner_suffix(name)
    mime = picture_mime(data, name)
    if mime is None or _RASTER_EXT_MIME.get(suffix.lower()) == mime:
        return name
    # ``POST /v1/files`` tells a picture by its bytes, so its name can end in anything.
    stem = name[: -len(suffix)] if suffix.lower() in _RASTER_EXT_MIME else name
    return stem + _RASTER_MIME_EXT[mime]


def _remove(paths: Sequence[Path]) -> None:
    from kiro_crew import platform_compat

    for path in paths:
        try:
            platform_compat.remove_with_retry(
                path, retry_hint="Delete it by hand once nothing has it open.", file_only=True
            )
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Crew API chat file copy left behind: %s", type(exc).__name__)
