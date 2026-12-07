"""The ``/api/file-diff/*`` routes: one diff's summary, then its pages.

- ``GET /api/file-diff/summary?path=<abs>&base=<base>&slot=<slot?>&view=<view?>``
  starts (or joins) the computation and waits up to :data:`SUMMARY_WAIT_SECS`;
  a diff still being computed answers ``status: computing`` and the client asks
  again with the same URL.
- ``GET /api/file-diff/hunks?diff_id=&start=&count=`` (``count`` at most
  :data:`HUNKS_PAGE_MAX`).
- ``GET /api/file-diff/lines?diff_id=&side=old|new&start=&count=`` (1-based,
  ``count`` at most :data:`LINES_PAGE_MAX`), for the context between hunks. A
  page stops at ``engine.PAGE_MAX_BYTES`` of text, so the client steps by the
  lines it received.
- ``GET /api/file-diff/blob?diff_id=&side=old|new``: a ``media`` diff's raw side,
  with HTTP Range.

Every route is the dashboard owner's only (``require_owner_dashboard_request``)
and is registered through the remote-chat guard like ``/api/file-diff``. A
sensitive path is 403. Which credential pass the texts get is the file viewer's
one verdict per request (``handlers/files.py`` ``_file_view_redactor``); a page
of a diff computed with no pass is refused to a request that now needs one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.file_diff import engine

#: How long the summary request waits for the computation before ``computing``.
SUMMARY_WAIT_SECS = 3.0
HUNKS_PAGE_MAX = 200
LINES_PAGE_MAX = 2000
_MAX_PATH_CHARS = 4096
_VIEWS = frozenset(
    {"text", "pretty", "cells", "cells_outputs", "extracted", "listing", "hex", "media"}
)
_SIDES = frozenset({"old", "new"})


def _files() -> Any:
    from kiro_crew.dashboard.handlers import files

    return files


def _caller(request: web.Request) -> str:
    return str(request.get("user", "dashboard"))


def _audit(
    request: web.Request, operation: str, outcome: str, resources: str, error: str = ""
) -> None:
    kwargs = {"error": error} if error else {}
    _files()._sel().log_api_access(
        caller=_caller(request), operation=operation, outcome=outcome, resources=resources, **kwargs
    )


def _bad(message: str, code: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=400)


def _gone() -> web.Response:
    return web.json_response(
        {"error": "This diff is no longer available", "code": "diff_expired"}, status=404
    )


def _int_param(request: web.Request, name: str, default: int, lo: int, hi: int) -> int | None:
    raw = request.query.get(name, "")
    if not raw:
        return default
    if not raw.isdigit() or len(raw) > 12:
        return None
    value = int(raw)
    return value if lo <= value <= hi else None


def _target_path(raw: str) -> str | None:
    """An absolute, normalized path as sent, or None. Not resolved: links are the open's to refuse."""
    if not raw or len(raw) > _MAX_PATH_CHARS or "\0" in raw:
        return None
    path = os.path.expanduser(raw) if raw.startswith("~") else raw
    if not os.path.isabs(path):
        return None
    return os.path.normpath(path)


def unc_refused(path: str) -> bool:
    """Whether the dashboard refuses *path* as an untrusted UNC path (Windows).

    Lexical, so it touches no share. Checked before any stat or repository
    lookup of the path: on Windows the first stat of ``\\\\host\\share\\x`` already
    sends the user's credentials to that host.
    """
    return bool(_files()._unc_path_refused(path))


def _unc_refusal() -> web.Response:
    return web.json_response(
        {"error": _files()._UNC_PATH_REFUSED_ERROR, "code": "unc_path_refused"}, status=400
    )


def _working_identity(path: str) -> tuple[str, int]:
    """The working file's state, so a changed file is a new job; and its size. Blocking."""
    try:
        st = os.lstat(path)
    except OSError:
        return "missing", 0
    return f"{st.st_mtime_ns}:{st.st_size}:{st.st_ino}:{st.st_mode}", st.st_size


def _recorded_change(state: Any, slot: Any, target: str) -> tuple[str, Mapping[str, Any] | None]:
    """``(why_not, change)`` for the newest change *slot*'s transcript records to *target*.

    Blocking: reads the transcript. ``why_not`` is ``"changing"`` while the
    running turn still edits the file, ``"not_edited"`` when nothing is recorded.
    """
    from kiro_crew.dashboard import session_files
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    project = getattr(slot, "project", "") or ""
    # pending paths are read here too: the handler already holds the slot.
    pending = session_files._pending_paths(slot)
    if any(session_files._resolve(p, project) == target for p in pending):
        return "changing", None
    clog = getattr(state, "conversation_log", None)
    rows = session_files._read_rows(clog, slot_history_key(slot), whole=True) if clog else []
    change = session_files.latest_change(rows, target, project)
    return ("", change) if change is not None else ("not_edited", None)


async def _snapshot_change(
    request: web.Request, target: str
) -> tuple[Mapping[str, Any] | None, str, web.Response | None]:
    """The recorded change a ``snapshot`` base diffs, its identity, or the refusal."""
    from kiro_crew.dashboard import session_files

    state = request.app["state"]
    key = request.query.get("slot", "").strip()
    slot, refusal = session_files._gated_slot(request, state, key, "file_diff_summary")
    if refusal is not None:
        return None, "", refusal
    try:
        why_not, change = await asyncio.to_thread(_recorded_change, state, slot, target)
    except (OSError, ValueError):
        return (
            None,
            "",
            web.json_response(
                {"error": "Transcript could not be read", "code": "transcript_unreadable"},
                status=503,
            ),
        )
    if change is None:
        if why_not == "changing":
            return None, "", web.json_response(engine.computing_summary())
        return (
            None,
            "",
            web.json_response(
                {"error": "This chat has no recorded change to that file", "code": "not_edited"},
                status=404,
            ),
        )
    blob = json.dumps(change, sort_keys=True, default=str).encode("utf-8", "surrogatepass")
    # ``sides.stage_snapshot`` reads the change's whole sides through
    # ``session_files.snapshot_sides``, which looks the change up again by slot
    # and path; the recorded change itself only names the job.
    located = {"slot_key": key, "path": target, "state": state}
    return located, hashlib.sha256(blob).hexdigest(), None


async def start_diff(
    path: str,
    *,
    base: str,
    view: str,
    redactor: Callable[[str], str] | None,
    change: Mapping[str, Any] | None = None,
    identity: str = "",
    wait_secs: float = SUMMARY_WAIT_SECS,
) -> tuple[engine.Job, dict[str, Any] | None]:
    """Start or join the diff of *path* against *base*; the job and its summary if it is done.

    The caller has refused an untrusted UNC path (:func:`unc_refused`) already:
    the stat here would reach the share.
    """
    size = 0
    if change is None:
        identity, size = await asyncio.to_thread(_working_identity, path)
    req = engine.DiffRequest(
        path=path,
        base=base,
        view=view,
        identity=identity,
        size_hint=size,
        redactor=redactor,
        change=change,
    )
    job = await asyncio.to_thread(engine.submit, req)
    return job, await engine.wait(job, wait_secs)


async def api_file_diff_summary(request: web.Request) -> web.Response:
    """GET /api/file-diff/summary -- a ``FileDiffSummary``."""
    files = _files()
    denied = await files.require_owner_dashboard_request(request, "file_diff_summary")
    if denied is not None:
        return denied
    path = _target_path(request.query.get("path", ""))
    if path is None:
        return _bad("absolute path required", "path_required")
    if unc_refused(path):
        return _unc_refusal()
    base = request.query.get("base", "") or engine.BASE_HEAD
    if not engine.valid_base(base):
        return _bad("unknown base", "invalid_base")
    view = request.query.get("view", "")
    if view and view not in _VIEWS:
        return _bad("unknown view", "invalid_view")
    if await asyncio.to_thread(files.is_sensitive_path, path):
        _audit(request, "file_diff_summary", "denied", path, "sensitive path")
        return web.json_response({"error": "Access denied", "code": "access_denied"}, status=403)
    change: Mapping[str, Any] | None = None
    identity = ""
    if base == engine.BASE_SNAPSHOT:
        change, identity, refusal = await _snapshot_change(request, path)
        if refusal is not None:
            return refusal
    redactor = await files._file_view_redactor(request)
    job, summary = await start_diff(
        path, base=base, view=view, redactor=redactor, change=change, identity=identity
    )
    if summary is None:
        return web.json_response(engine.computing_summary(job.diff_id))
    summary = dict(summary)
    status = int(summary.pop("_http_status", 200))
    _audit(
        request,
        "file_diff_summary",
        "denied" if status == 403 else "allowed",
        f"path={path}",
        str(summary.get("reason", "")),
    )
    if status == 403:
        return web.json_response({"error": "Access denied", "code": "access_denied"}, status=403)
    if status == 404:
        return web.json_response({"error": "File not found", "code": "not_found"}, status=404)
    return web.json_response(summary)


async def _page_entry(request: web.Request, operation: str) -> tuple[str, web.Response | None]:
    """The requested ``diff_id``, after the owner gate and the audience check."""
    files = _files()
    denied = await files.require_owner_dashboard_request(request, operation)
    if denied is not None:
        return "", denied
    diff_id = request.query.get("diff_id", "")
    from kiro_crew.dashboard.file_diff import cache

    if not cache.valid_diff_id(diff_id):
        return "", _bad("invalid diff id", "invalid_diff_id")
    mode = await asyncio.to_thread(engine.entry_mode, diff_id)
    if mode is None:
        return "", _gone()
    # A diff computed with less redaction than this request needs (the owner turned
    # the switch back on, or another audience asks) is never served: it asks for a
    # new summary.
    wanted = engine.redaction_mode(await files._file_view_redactor(request))
    if not engine.serves(mode, wanted):
        _audit(request, operation, "denied", f"diff_id={diff_id}", f"redaction {mode} < {wanted}")
        return "", _gone()
    return diff_id, None


async def api_file_diff_hunks(request: web.Request) -> web.Response:
    """GET /api/file-diff/hunks -- a ``FileDiffHunksPage``."""
    diff_id, refusal = await _page_entry(request, "file_diff_hunks")
    if refusal is not None:
        return refusal
    start = _int_param(request, "start", 0, 0, 10**12)
    count = _int_param(request, "count", HUNKS_PAGE_MAX, 1, HUNKS_PAGE_MAX)
    if start is None or count is None:
        return _bad("invalid page", "invalid_page")
    page = await asyncio.to_thread(engine.hunks_page, diff_id, start, count)
    if page is None:
        return _gone()
    return web.json_response(page)


async def api_file_diff_lines(request: web.Request) -> web.Response:
    """GET /api/file-diff/lines -- a ``FileDiffLinesPage``."""
    diff_id, refusal = await _page_entry(request, "file_diff_lines")
    if refusal is not None:
        return refusal
    side = request.query.get("side", "")
    if side not in _SIDES:
        return _bad("side must be old or new", "invalid_side")
    start = _int_param(request, "start", 1, 1, 10**12)
    count = _int_param(request, "count", LINES_PAGE_MAX, 1, LINES_PAGE_MAX)
    if start is None or count is None:
        return _bad("invalid page", "invalid_page")
    page = await asyncio.to_thread(engine.lines_page, diff_id, side, start, count)
    if page is None:
        return _gone()
    return web.json_response(page)


def _media_type(path: str, kind: str) -> str:
    guessed, _ = mimetypes.guess_type(path)
    if kind == "svg":
        return "image/svg+xml"
    if guessed and guessed.split("/", 1)[0] in ("image", "video", "audio"):
        return guessed
    if kind == "pdf":
        return "application/pdf"
    return "application/octet-stream"


async def api_file_diff_blob(request: web.Request) -> web.StreamResponse:
    """GET /api/file-diff/blob -- one raw side of a ``media`` diff, Range supported."""
    diff_id, refusal = await _page_entry(request, "file_diff_blob")
    if refusal is not None:
        return refusal
    side = request.query.get("side", "")
    if side not in _SIDES:
        return _bad("side must be old or new", "invalid_side")
    found = await asyncio.to_thread(engine.media_side, diff_id, side)
    if found is None:
        return _gone()
    content_type = _media_type(found.name, found.kind)
    headers = {
        "Content-Type": content_type,
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline; filename*=UTF-8''"
        + urllib.parse.quote(found.name, safe=""),
        # Content-addressed: the id names these bytes for as long as it exists.
        "Cache-Control": "private, max-age=3600",
    }
    if content_type == "image/svg+xml":
        headers["Content-Security-Policy"] = "script-src 'none'; style-src 'unsafe-inline'"
    return web.FileResponse(found.raw, headers=headers)
