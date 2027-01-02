"""The ``/api/file-diff/*`` routes: one diff's summary, then its pages.

- ``GET /api/file-diff/summary?path=<abs>&base=<base>&slot=<slot?>&view=<view?>&change=<id?>``
  starts (or joins) the computation and waits up to :data:`SUMMARY_WAIT_SECS`;
  a diff still being computed answers ``status: computing`` and the client asks
  again with the same URL.
- ``GET /api/file-diff/hunks?diff_id=&start=&count=`` (``count`` at most
  :data:`HUNKS_PAGE_MAX`).
- ``GET /api/file-diff/lines?diff_id=&side=old|new&start=&count=`` (1-based,
  ``count`` at most :data:`LINES_PAGE_MAX`), for the context between hunks. A
  page stops at ``engine.PAGE_MAX_BYTES`` of text, so the client steps by the
  lines it received. With ``offset=<byte>`` it answers one part of line ``start``
  from that byte, the rest of a line cut at ``index.LINE_CUT_BYTES``.
- ``GET /api/file-diff/blob?diff_id=&side=old|new``: a ``media`` diff's raw side,
  with HTTP Range, under that side's own type (``media_mime``).

Every route is the dashboard owner's only (``require_owner_dashboard_request``)
and is registered through the remote-chat guard like ``/api/file-diff``. A
sensitive path is 403. Which credential pass the texts get is the file viewer's
one verdict per request (``handlers/files.py`` ``_file_view_redactor``); a page
of a diff computed with less redaction than the request needs, or of a redacted
diff computed under other rules (``engine.rules_token``), is refused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import ntpath
import os
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any, cast

from aiohttp import web

from kiro_crew.dashboard.file_diff import disposition, engine, safe_open
from kiro_crew.dashboard.opened_file_response import OpenedFileResponse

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


# A change id is a timestamp and two blob ids joined by ``|``.
_MAX_CHANGE_ID_CHARS = 512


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
    # ``isdigit`` alone admits digits ``int`` refuses (a superscript two).
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 12:
        return None
    value = int(raw)
    return value if lo <= value <= hi else None


def _target_path(raw: str) -> str | None:
    """An absolute, normalized path as sent, or None. Not resolved: links are the open's to refuse.

    Blocking: a ``~user`` path looks the account up.
    """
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


def _sensitive_verdict(files: Any, path: str) -> str:
    """``""`` for a path that may be read, ``"sensitive"`` for a match, ``"busy"`` for a stall.

    The sensitive-path gate refuses a path it could not verify within its budget
    exactly as it refuses a match. That is a retry, not a denial: answered as
    "Access denied" it tells the person an ordinary file is off limits and writes
    a match into the audit log that never happened. Blocking: resolves the path.
    """
    if not files.is_sensitive_path(path):
        return ""
    from kiro_crew.security.paths import (
        as_written_refusal,
        is_unverifiable_path_refusal,
        sensitive_path_refusal,
    )

    reason = sensitive_path_refusal(path) or as_written_refusal(path)
    return "busy" if reason and is_unverifiable_path_refusal(reason) else "sensitive"


async def admit_path(path: str) -> str | None:
    """*path* as the routes judge and open it, or None for an untrusted UNC path.

    A share under a mapped drive is the file browser's spelling of that drive's
    files, so it is admitted in the drive's spelling, as ``_validate_dashboard_path``
    admits it for the file viewer. The lookup reads the drive table, off the loop.
    """
    if not unc_refused(path):
        return path
    mapped = await asyncio.to_thread(_files()._drive_spelling, path)
    if not mapped or unc_refused(mapped):
        return None
    return mapped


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


def _same_file(target: str) -> Callable[[str], bool]:
    """A test for whether a recorded path names the file *target* names.

    Everywhere but Windows that is the same normalized path. On Windows one file
    has many spellings, and the transcript holds whichever the agent wrote: any
    letter case, a share or a drive letter mapped to it, one of two letters
    mapped to the same share or to a folder above it. The diff routes admit a
    share under a mapped drive in the drive's spelling (:func:`admit_path`), so
    both sides are compared by one lexical identity: the drive letter replaced by
    the share it is mapped to, in lower case. Inside a WSL distro names differ by
    case, so there they are kept as written (:func:`_comparable`). Nothing is
    resolved, so no share is touched. Blocking: reads the drive table once.
    """
    if not _files().platform_compat.IS_WINDOWS:
        return lambda recorded: recorded == target
    from kiro_crew.dashboard.chat_folders_paths import _comparable, _mapped_drives

    roots = {
        letter.upper(): ntpath.normpath(remote).rstrip("\\")
        for letter, remote in _mapped_drives().items()
    }

    def identity(path: str) -> str:
        try:
            text = ntpath.normpath(path)
        except ValueError:  # a NUL byte in the path
            return path
        if _files().platform_compat.names_a_verbatim_only_file(text):
            if text[:8].upper() == "\\\\?\\UNC\\":
                text = "\\\\" + text[8:]
            else:
                root = roots.get(text[4:6].upper()) if text[5:7] == ":\\" else None
                if not root:
                    return ntpath.normcase(text)
                text = root + text[6:]
            return "\\\\?\\UNC" + "\\".join(_comparable(text.split("\\")))[1:]
        if text[:8].upper() == "\\\\?\\UNC\\":
            text = "\\\\" + text[8:]
        elif text[:4] == "\\\\?\\" and text[5:7] == ":\\":
            text = text[4:]
        root = roots.get(text[:2].upper()) if text[1:2] == ":" else None
        if root:
            text = root + text[2:]
        # Only a share names a host: in ``C:\x\wsl$`` that name is a folder's.
        if text[:2] == "\\\\":
            return "\\".join(_comparable(text.split("\\")))
        return ntpath.normcase(text)

    want = identity(target)
    return lambda recorded: identity(recorded) == want


def _recorded_change(
    state: Any, slot: Any, target: str, change_id: str | None = None
) -> tuple[str, Mapping[str, Any] | None, str]:
    """``(why_not, change, spelling)`` for the newest change *slot*'s transcript records to *target*.

    Blocking: reads the transcript. ``why_not`` is ``"changing"`` while the
    running turn still edits the file or the snapshot store is still writing a
    side of the change, ``"expired"`` when a stored side is gone, ``"not_edited"``
    when nothing is recorded. With *change_id* (the client's ``change`` query)
    only that recorded change counts, and one that is not on record is
    ``"expired"``: a view opened on an earlier edit never shows a later one.
    *spelling* is the recorded path of that change, resolved: the later lookup of
    its sides finds the same record by it.
    """
    from kiro_crew.dashboard import session_files
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    project = getattr(slot, "project", "") or ""
    same = _same_file(target)
    # pending paths are read here too: the handler already holds the slot.
    pending = [session_files._resolve(p, project) for p in session_files._pending_paths(slot)]
    # A pinned change is a finished record the running turn cannot alter: only a lookup of
    # the newest change waits for that turn. A bare time stamp (the Edited list's own) pins
    # nothing, so it is a lookup of the newest change too.
    pinned = session_files._parse_change_id(change_id) != (None, None)
    if not pinned and any(p is not None and same(p) for p in pending):
        return "changing", None, target
    clog = getattr(state, "conversation_log", None)
    rows = session_files._read_rows(clog, slot_history_key(slot), whole=True) if clog else []
    change = session_files.latest_change(rows, target, project, same=same, change_id=change_id)
    if change is None:
        return ("expired" if change_id is not None else "not_edited"), None, target
    if session_files.change_is_storing(change):
        # The turn is done but its capture has not written a stored side yet.
        # No job starts: one would read that side as expired and end the poll.
        return "changing", None, target
    if session_files.change_is_expired(change):
        # Asked on every request, so a kept result is never answered once a
        # stored side it was computed from is gone.
        return "expired", None, target
    return "", change, session_files._resolve(str(change.get("path", "")), project) or target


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
    raw_change = request.query.get("change")
    if raw_change is not None and len(raw_change) > _MAX_CHANGE_ID_CHARS:
        return None, "", _bad("change is too long", "bad_change")
    try:
        why_not, change, spelling = await asyncio.to_thread(
            _recorded_change, state, slot, target, raw_change or None
        )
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
        if why_not == "expired":
            gone = engine.refusal_summary(engine.DiffRefusal("snapshot_expired"))
            return None, "", web.json_response(gone)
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
    # ``session_files.snapshot_sides``, which checks the slot and path again and
    # serves this very record: a later edit of the file is a different job.
    located = {"slot_key": key, "path": spelling, "state": state, "change": change}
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
    return job, await engine.wait(job, wait_secs, identity=req.identity)


async def api_file_diff_summary(request: web.Request) -> web.Response:
    """GET /api/file-diff/summary -- a ``FileDiffSummary``."""
    files = _files()
    denied = await files.require_owner_dashboard_request(request, "file_diff_summary")
    if denied is not None:
        return denied
    # Off the loop: ``~user`` is an account lookup, which a directory service can hold.
    path = await asyncio.to_thread(_target_path, request.query.get("path", ""))
    if path is None:
        return _bad("absolute path required", "path_required")
    asked_path = path
    path = await admit_path(path)
    if path is None:
        _audit(request, "file_diff_summary", "denied", asked_path, "unc_path_refused")
        return _unc_refusal()
    base = request.query.get("base", "") or engine.BASE_HEAD
    if not engine.valid_base(base):
        return _bad("unknown base", "invalid_base")
    view = request.query.get("view", "")
    if view and view not in _VIEWS:
        return _bad("unknown view", "invalid_view")
    verdict = await asyncio.to_thread(_sensitive_verdict, files, path)
    if verdict == "busy":
        return cast(
            web.Response,
            files._probe_busy_response(
                resource=path, operation="file_diff_summary", caller=_caller(request)
            ),
        )
    if verdict:
        _audit(request, "file_diff_summary", "denied", path, "sensitive path")
        return web.json_response({"error": "Access denied", "code": "access_denied"}, status=403)
    change: Mapping[str, Any] | None = None
    identity = ""
    if base == engine.BASE_SNAPSHOT:
        change, identity, refusal = await _snapshot_change(request, path)
        if refusal is not None:
            return refusal
    # The owner's switch is about the files on disk. A recorded change's sides are the
    # transcript's own text, which ``/api/project/session-file-diff`` delivers masked
    # whatever the switch says, so a snapshot diff runs the full pass for the owner too.
    redactor = (
        files.redact if base == engine.BASE_SNAPSHOT else await files._file_view_redactor(request)
    )
    job, summary = await start_diff(
        path, base=base, view=view, redactor=redactor, change=change, identity=identity
    )
    if summary is None:
        return web.json_response(engine.computing_summary(job.diff_id))
    summary = dict(summary)
    status = int(summary.pop("_http_status", 200))
    # A safety refusal is a denial whatever its status: one table decides (``disposition``).
    outcome, error = disposition.summary_outcome(summary)
    _audit(request, "file_diff_summary", outcome, f"path={path}", error)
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
    state = await asyncio.to_thread(engine.entry_state, diff_id)
    if state is None:
        return "", _gone()
    mode, rules = state
    # A diff computed with less redaction than this request needs (the owner turned
    # the switch back on, or another audience asks) is never served: it asks for a
    # new summary.
    wanted = engine.redaction_mode(await files._file_view_redactor(request))
    if not engine.serves(mode, wanted):
        _audit(request, operation, "denied", f"diff_id={diff_id}", f"redaction {mode} < {wanted}")
        return "", _gone()
    # Nor is a redacted diff computed under other rules (an earlier gateway process,
    # or a context installed since): the new summary redacts with the rules in force.
    if not engine.current_rules(mode, rules):
        _audit(
            request, operation, "denied", f"diff_id={diff_id}", f"redaction {mode} rules changed"
        )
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
    # ``offset``: one part of line ``start`` from that byte, the rest of a cut line.
    offset = _int_param(request, "offset", 0, 0, 10**12) if "offset" in request.query else None
    if start is None or count is None or ("offset" in request.query and offset is None):
        return _bad("invalid page", "invalid_page")
    page = await asyncio.to_thread(engine.lines_page, diff_id, side, start, count, offset)
    if page is None:
        return _gone()
    return web.json_response(page)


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
    # This side's own type, from its bytes (``media_mime``): never the name's, nor the other side's.
    content_type = found.content_type
    headers = {
        "Content-Type": content_type,
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline; filename*=UTF-8''"
        + urllib.parse.quote(found.name, safe=""),
        # Never reused from the browser's cache: every view of a side passes this
        # route's audience check again, so a turned-on credential pass is honoured.
        "Cache-Control": "no-store",
    }
    if content_type == "image/svg+xml":
        # The same policy `api_file_raw` gives an SVG: `sandbox` gives the document an
        # opaque origin and `form-action 'none'` keeps a form in its markup inert, so
        # opening the side in its own tab cannot submit as the dashboard.
        headers["Content-Security-Policy"] = (
            "script-src 'none'; style-src 'unsafe-inline'; form-action 'none'; sandbox"
        )
    # Sent from one no-follow open, never by name again: a link planted at the
    # name after `media_side` checked it is refused here, not followed.
    try:
        fobj = await asyncio.to_thread(safe_open.open_read, found.raw, single_link=True)
    except OSError:
        _audit(request, "file_diff_blob", "denied", f"diff_id={diff_id}", "no_follow_refused")
        return _gone()
    return OpenedFileResponse(fobj, headers=headers)
