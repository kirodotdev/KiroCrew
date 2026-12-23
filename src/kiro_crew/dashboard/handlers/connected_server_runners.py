"""The gateway legs of the ``runner_targets`` and ``runner_run`` tools.

``POST /api/connected-servers/runner-targets`` and
``POST /api/connected-servers/runner-run`` are MCP-only machine routes
(``server_internal_paths``): the caller holds the internal authority and a
session key the transport attests, as for ``aws_access``. A chat's agent
reaches a runner pool on a connected Kiro Crew Server through them,
signed in as the person who connected it (the member token in the vault,
:mod:`kiro_crew.connected_servers.store`), which the agent never sees.

Both answer ``feature_off`` while Session Environments (its preview, or its
developer flag under it) is off, and ``CONNECTED_SERVERS_OFF`` in a
build that locks the ``tunnel`` control. The work is
:mod:`kiro_crew.connected_servers.runner_run`; this module only establishes who
is asking and which server they mean. Each run is a SEL row naming the server,
the pool and the command's first 200 characters.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import time
from typing import Any, Optional

from aiohttp import web

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.member_memory_auth import session_key_is_attested

#: A run's body carries the archive as base64; the gateway takes 60 MiB bodies.
MAX_BODY_BYTES = 56 * (1 << 20)
_NO_STORE = {"Cache-Control": "no-store"}


def _answer(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers=_NO_STORE)


def _error(message: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status, headers=_NO_STORE)


async def _caller(request: web.Request) -> tuple[str, Optional[web.Response]]:
    """The attested session asking, or the refusal to answer with."""
    from kiro_crew.connected_servers.flag import refusal
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("tunnel"):
        return "", _error(
            "Kiro Crew Servers are turned off in this build.", "CONNECTED_SERVERS_OFF", 404
        )
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        return "", _error("caller session is not attested", "session_unattested", 403)
    why = refusal()
    if why is not None:
        return "", _error(why, "feature_off", 409)
    return session_key, None


def _pick_server(named: Any) -> tuple[Optional[dict[str, str]], Optional[web.Response]]:
    from kiro_crew.connected_servers import store

    rows = store.servers()
    if not rows:
        return None, _error(
            "No Kiro Crew Server is connected. Connect one in Settings > Session Environments.",
            "NOT_CONNECTED",
            409,
        )
    wanted = named.strip() if isinstance(named, str) else ""
    if wanted:
        match = [r for r in rows if wanted in (r["id"], r["name"], r["url"])]
        if not match:
            names = ", ".join(r["name"] for r in rows)
            return None, _error(
                f"No connected server {wanted}; connected: {names}.", "NOT_FOUND", 404
            )
        return match[0], None
    if len(rows) > 1:
        names = ", ".join(r["name"] for r in rows)
        return None, _error(f"Name the server: {names}.", "SERVER_AMBIGUOUS", 400)
    return rows[0], None


def _sign_in(row: dict[str, str]) -> tuple[str, Optional[web.Response]]:
    from kiro_crew.connected_servers import store

    conn = store.connection(row["id"])
    if conn is None:
        return "", _error(
            f"{row['name']} has no sign-in here; connect it again in Settings > Session Environments.",
            "SIGNED_OUT",
            409,
        )
    return conn.token, None


def _refused(exc: Any) -> web.Response:
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 500 else 502
    if exc.code == "SIGNED_OUT":
        status = 409
    return _error(str(exc), str(exc.code), status)


async def _server(body: dict[str, Any]) -> Any:
    """``(row, token, None)`` for the server the call names, else ``(None, "", refusal)``."""
    row, refused = await asyncio.to_thread(_pick_server, body.get("server"))
    if row is None:
        return None, "", refused
    token, refused = await asyncio.to_thread(_sign_in, row)
    if refused is not None:
        return None, "", refused
    return row, token, None


async def api_runner_targets(request: web.Request) -> web.Response:
    from kiro_crew.connected_servers import runner_run
    from kiro_crew.connected_servers.client import ServerRefused

    _key, refused = await _caller(request)
    if refused is not None:
        return refused
    body, error = await read_bounded_json(request, allow_absent=True)
    if error is not None:
        return error
    row, token, refused = await _server(body or {})
    if refused is not None:
        return refused
    try:
        pools = await runner_run.targets(row["url"], token)
    except ServerRefused as exc:
        return _refused(exc)
    return _answer({"server": row["name"], "pools": pools})


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _whole(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _run_request(body: dict[str, Any]) -> Any:
    """A :class:`~kiro_crew.connected_servers.runner_run.RunRequest` from the tool's body, or
    the reason it is not one."""
    from kiro_crew.connected_servers import pool_client, runner_run

    command = body.get("command")
    resume = _text(body.get("continue"), 80)
    if not resume and (not isinstance(command, str) or not command.strip()):
        return "command is required"
    requires = body.get("requires") or {}
    if not isinstance(requires, dict):
        return 'requires must be an object such as {"os": "macos", "arch": "arm64"}'
    try:
        archive = base64.b64decode(body.get("archive") or "", validate=True)
    except (binascii.Error, TypeError, ValueError):
        return "archive must be base64"
    if len(archive) > pool_client.MAX_ARCHIVE_BYTES:
        return f"the files to send are over {pool_client.MAX_ARCHIVE_BYTES >> 20} MiB compressed"
    collect = body.get("collect") or []
    if not isinstance(collect, list) or not all(isinstance(p, str) for p in collect):
        return "collect must be a list of paths"
    return runner_run.RunRequest(
        command=command if isinstance(command, str) else "",
        requires=requires,
        pool=_text(body.get("pool"), 80),
        timeout_seconds=_whole(body.get("timeout_seconds"), runner_run.DEFAULT_TIMEOUT_SECONDS),
        wait_seconds=_whole(body.get("wait_seconds"), runner_run.DEFAULT_WAIT_SECONDS),
        archive=archive,
        collect=tuple(collect),
        keep=body.get("keep") is not False,
        resume=resume,
    )


async def _files_of(lease: Any, body: dict[str, Any]) -> Any:
    """``(files, None)`` for a chat on a runner, signed in to that runner's own server,
    else ``(None, refusal)``."""
    from kiro_crew.connected_servers.chat_files import ChatFiles

    own, token, refused = await _server({"server": lease.server_id})
    if own is None:
        return None, refused
    files = ChatFiles.named(body.get(contract.CHAT_FILES), own["url"], token, lease.lease_id)
    if files is None:
        return None, _error("the call names no files of this chat", "invalid_request", 400)
    return files, None


def _audit(session_key: str, server: str, request: Any, outcome: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=f"session:{session_key}"[:120],
        operation="connected_servers.runner_run",
        outcome=outcome,
        resources=f"server={server} pool={request.pool or '-'} command={request.command[:200]}",
    )


async def api_runner_run(request: web.Request) -> web.Response:
    from kiro_crew.connected_servers import chat_files, runner_run
    from kiro_crew.connected_servers.client import ServerRefused

    session_key, refused = await _caller(request)
    if refused is not None:
        return refused
    body, error = await read_bounded_json(request, max_bytes=MAX_BODY_BYTES)
    if error is not None:
        return error
    body = body or {}
    made = _run_request(body)
    if isinstance(made, str):
        return _error(made, "invalid_request", 400)
    try:
        lease = await asyncio.to_thread(chat_files.lease_of, session_key)
    except chat_files.FilesUnavailable as exc:
        return _error(str(exc), "files_unavailable", 409)
    if lease is not None and not body.get("server"):
        # Of several connected servers, a chat on a runner means its own.
        body["server"] = lease.server_id
    row, token, refused = await _server(body)
    if refused is not None:
        return refused
    if lease is not None:
        files, refused = await _files_of(lease, body)
        if files is None:
            return refused
        made = dataclasses.replace(made, archive=b"", chat=files)
    label = runner_run.label_for(session_key, made.requires, made.pool)
    try:
        outcome = await runner_run.run(row["url"], token, made, label, clock=time.monotonic)
    except ServerRefused as exc:
        await asyncio.to_thread(_audit, session_key, row["name"], made, "refused")
        return _refused(exc)
    await asyncio.to_thread(_audit, session_key, row["name"], made, str(outcome.get("status")))
    return _answer({"server": row["name"], **outcome})
