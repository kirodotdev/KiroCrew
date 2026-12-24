"""``POST /api/mcp/project-servers/approve``: the ``mcp.project_server`` card's Apply.

Records one server of a folder's own MCP file as approved
(:func:`kiro_crew.project_mcp_approvals.approve`), then restarts open chats, so the
next session in that folder starts it. Hooked by the change-card middleware
(``change_card_catalog.HOOKED_ROUTES``), so a card's Apply marks the card applied.
Owner-only: an agent never reaches it, so only the person's press on the card
writes the record. The record is written only when the file still launches what
the card showed (``fingerprint``); a file changed since answers 409 and the next
session in that folder raises a card for the new launch. A record at its bounds
answers 409 too, before any chat restarts. A record that exists but cannot be
read answers 503 and is left as it is, with no chat restarted.

An approval and each of those three refusals write one security event of their own
(:func:`_audit`), never with the launch: its arguments or environment can hold a token.
"""

from __future__ import annotations

import asyncio
import logging
import os
import string
import threading

from aiohttp import web

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.project_mcp_approvals import (
    MAX_FOLDER_CHARS,
    MAX_SERVER_NAME_CHARS,
    ApprovalStale,
    ProjectServer,
    RecordFull,
    RecordUnreadable,
    approve,
)
from kiro_crew.project_mcp_files import PROJECT_MCP_FILES
from kiro_crew.terminal_safe import reads_as_written

logger = logging.getLogger(__name__)

#: The event write's own thread, so a slow log never holds a worker ``approve`` needs.
#: Built by :func:`_approve_off_loop`: building starts threads, a ``submit`` only enqueues.
#: shortcut: its queue has no bound, bound it if a press can ever come from a script.
_audit_pool: EnqueueOnlyThreadPoolExecutor | None = None
_audit_pool_lock = threading.Lock()
#: The longest server name or folder the event shows.
_AUDIT_TEXT_CHARS = 200


def _is_fingerprint(value: object) -> bool:
    """A sha256 hex digest, the shape :func:`project_mcp_approvals.fingerprint` returns."""
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


_HEX = frozenset(string.digits + "abcdef")


def _refuse(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _approve_off_loop(folder: str, file: str, server: str, expected: str) -> ProjectServer:
    """:func:`approve`, on a worker thread, once the event write's thread exists."""
    global _audit_pool
    try:
        with _audit_pool_lock:
            if _audit_pool is None:
                _audit_pool = EnqueueOnlyThreadPoolExecutor(1, "mc-mcp-audit")
    except Exception:  # noqa: BLE001 - an audit failure must not break the request
        logger.debug("could not start the project MCP approval event thread", exc_info=True)
    return approve(folder, file, server, expected)


def _shown(text: str, what: str) -> str:
    """*text* exactly as it is, or only its length. Nothing is quoted, escaped or cut
    here, so the log's own redaction reads the raw text. A text is shown only when it can
    stand on a line of its own and pass for nothing else: every character prints and
    none shows as nothing (:func:`reads_as_written`), no double quote, no leading ``<``
    (how the length form starts), no ``\\x0a`` in any case (how ``kirocrew security``
    prints a line break), 200 at most."""
    if (
        text.isprintable()
        and reads_as_written(text)
        and '"' not in text
        and text[:1] != "<"
        and "\\x0a" not in text.lower()
        and len(text) <= _AUDIT_TEXT_CHARS
    ):
        return text
    return f"<{len(text)}-character {what}>"


def _audit(request: web.Request, code: str, server: str, sha: str, file: str, folder: str) -> None:
    """Queue this press's own security event (a refusal when *code* names one). Never
    raises and is never awaited, so a failing or slow write leaves the answer alone.

    Three lines: the fingerprint's first 12 characters and the file (the request's own,
    checked to be hex and a project MCP file), the folder, the server name. The name is
    last: the log clears everything after a text it reads as the start of a key."""
    try:
        # Function-local: ``dashboard.server`` imports the handlers. Read on a live request.
        from kiro_crew.dashboard.server import audit_actor
        from kiro_crew.sel import sel
        from kiro_crew.sel_request_provenance import current_request_forwarded

        caller, forwarded = audit_actor(request, "dashboard_user"), current_request_forwarded()
        outcome = "denied" if code else "approved"
        resources = f'{sha[:12]} {file}\n{_shown(folder, "folder")}\n{_shown(server, "name")}'

        def write() -> None:
            try:
                sel().log_api_access(
                    caller=caller,
                    forwarded=forwarded,
                    operation=f"project_mcp_approval.{outcome}",
                    outcome=outcome,
                    source="project-mcp-approval",
                    resources=resources,
                    error=code,
                )
            except Exception:  # noqa: BLE001 - an audit failure must not break the request
                logger.debug("could not write the project MCP approval event", exc_info=True)

        if _audit_pool is not None:
            _audit_pool.submit(write)
    except Exception:  # noqa: BLE001 - an audit failure must not break the request
        logger.debug("could not queue the project MCP approval event", exc_info=True)


async def api_mcp_project_server_approve(request: web.Request) -> web.Response:
    """Body: ``{"folder", "file", "server", "fingerprint"}``."""
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_project_server_approve")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return _refuse(400, "invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _refuse(400, "body_not_object", "body must be an object")
    folder, file = body.get("folder"), body.get("file")
    server, expected = body.get("server"), body.get("fingerprint")
    if not isinstance(folder, str) or not os.path.isabs(folder) or len(folder) > MAX_FOLDER_CHARS:
        return _refuse(400, "invalid_param", "'folder' must be an absolute path")
    if file not in PROJECT_MCP_FILES:
        return _refuse(400, "invalid_param", "'file' must be a project MCP file")
    if not isinstance(server, str) or not server or len(server) > MAX_SERVER_NAME_CHARS:
        return _refuse(400, "invalid_param", "'server' must name a server")
    if not isinstance(expected, str) or not _is_fingerprint(expected):
        return _refuse(400, "invalid_param", "'fingerprint' must be a sha256 digest")
    try:
        done = await asyncio.to_thread(_approve_off_loop, folder, file, server, expected)
    except ApprovalStale:
        _audit(request, "changed", server, expected, file, folder)
        return _refuse(
            409,
            "changed",
            f"'{server}' changed in {file} after this card was shown. Start a new chat "
            "in that folder to see the new card.",
        )
    except RecordFull:
        _audit(request, "record_full", server, expected, file, folder)
        return _refuse(
            409,
            "record_full",
            "Kiro Crew can't record more approvals. Remove servers you don't use from this "
            "folder's MCP file, or delete project folders you don't use, then try again.",
        )
    except RecordUnreadable:
        _audit(request, "record_unreadable", server, expected, file, folder)
        return _refuse(
            503,
            "record_unreadable",
            "Kiro Crew couldn't read its record of approved project servers, so it "
            "didn't change it. Try again in a moment.",
        )
    _audit(request, "", done.name, expected, file, done.folder)
    from kiro_crew.dashboard.handlers.sessions import _reset_all_sessions

    reset = int(await _reset_all_sessions(request))
    return web.json_response(
        {
            "approved": done.name,
            "folder": done.folder,
            "file": done.file,
            "sessions_reset": reset,
        }
    )
