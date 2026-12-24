"""The runner-pool calls this gateway makes to a Kiro Crew Server.

The same transport and the same refusals as :mod:`.client` (no environment
credential, no redirect, a bounded answer, :class:`~.client.ServerRefused` with a
typed code), signed in with the person's member token. These are what the
``runner_targets`` and ``runner_run`` tools reach a pool through
(:mod:`.runner_run`): list the pools the person may use, borrow a runner
(an ``aux`` lease), send files, run a command, bring files back, give the
runner back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Optional
from urllib.parse import quote

from kiro_crew.connected_servers import lease_secrets
from kiro_crew.connected_servers.client import (
    API_PREFIX,
    SERVER_ERROR,
    USER_AGENT,
    ServerRefused,
    _all_pages,
    _fetch,
    _refused,
    _request,
)
from kiro_crew.connected_servers.lease_secret_contract import secret_headers

#: Answer time for a command call: the server waits up to 55 s before it answers 202.
EXEC_CALL_SECONDS = 75.0
#: The longest a file transfer may take, either way.
TRANSFER_SECONDS = 300.0
#: The largest archive sent to or brought back from a runner. The server takes 64 MiB;
#: the tool's own call to this gateway carries it as base64 inside a 60 MiB body.
MAX_ARCHIVE_BYTES = 40 * (1 << 20)
ARCHIVE_TYPE = "application/gzip"


def _lease_path(lease_id: str) -> str:
    return API_PREFIX + "/leases/" + quote(lease_id, safe="")


async def _secret(url: str, lease_id: str) -> dict[str, str]:
    """The header that shows the lease's secret, none when this gateway holds none."""
    return secret_headers(await asyncio.to_thread(lease_secrets.recall, url, lease_id))


def _field(payload: Any, key: str, status: int, operation: str) -> dict[str, Any]:
    value = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(value, dict):
        raise ServerRefused(SERVER_ERROR, f"the {operation} answer has no {key}", status=status)
    return value


async def list_compute(url: str, token: str) -> list[dict[str, Any]]:
    """``GET /api/v1/compute``: where the person may run work, what is free, the typical wait."""
    status, payload = await _request("GET", url + API_PREFIX + "/compute", token=token)
    if status != 200:
        raise _refused(status, payload, "compute")
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list):
        raise ServerRefused(SERVER_ERROR, "the compute list is not a list", status=status)
    return [p for p in choices if isinstance(p, dict)]


async def list_leases(url: str, token: str, state: str = "") -> list[dict[str, Any]]:
    """``GET /api/v1/leases``: the person's live leases (or those in ``state``)."""
    query = "?limit=500" + (f"&state={quote(state, safe='')}" if state else "")
    return await _all_pages(
        url + API_PREFIX + "/leases" + query,
        token,
        "leases",
        lambda status, payload: _refused(status, payload, "leases"),
    )


async def request_lease(url: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    """``POST /api/v1/leases``: the new lease, its secret kept (:mod:`.lease_secrets`).

    A 409 ``unsatisfiable`` keeps its message. A body with ``fork_from`` shows that
    lease's secret, which copying its sandbox takes.
    """
    source = str(body.get("fork_from") or "")
    status, payload = await _request(
        "POST",
        url + API_PREFIX + "/leases",
        token=token,
        body=body,
        headers=await _secret(url, source) if source else None,
    )
    if status != 201:
        raise _refused_with_message(status, payload, "borrow")
    lease = _field(payload, "lease", status, "borrow")
    secret = payload.get("exec_secret")
    if isinstance(secret, str) and secret:
        lease_id = str(lease.get("id") or "")
        try:
            await asyncio.to_thread(lease_secrets.remember, url, lease_id, secret)
        except Exception:
            # Nothing here could ever work in it: give the runner back.
            with contextlib.suppress(ServerRefused):
                await end_lease(url, token, lease_id)
            raise
    return lease


async def get_lease(url: str, token: str, lease_id: str) -> dict[str, Any]:
    status, payload = await _request("GET", url + _lease_path(lease_id), token=token)
    if status != 200:
        raise _refused(status, payload, "lease")
    return _field(payload, "lease", status, "lease")


async def change_lease(
    url: str, token: str, lease_id: str, action: str, body: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """``release`` or ``resume`` a lease (``POST``); the lease after."""
    status, payload = await _request(
        "POST", url + _lease_path(lease_id) + "/" + action, token=token, body=body or {}
    )
    if status != 200:
        raise _refused_with_message(status, payload, action)
    return _field(payload, "lease", status, action)


async def end_lease(url: str, token: str, lease_id: str) -> None:
    """``DELETE /api/v1/leases/{id}``: end the lease now."""
    status, payload = await _request("DELETE", url + _lease_path(lease_id), token=token)
    if status != 204:
        raise _refused_with_message(status, payload, "end")
    await asyncio.to_thread(lease_secrets.forget, url, lease_id)


async def upload(url: str, token: str, lease_id: str, archive: bytes) -> str:
    """``POST .../uploads``: send a gzip tar for the next command; its upload id."""
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
        "Content-Type": ARCHIVE_TYPE,
        **await _secret(url, lease_id),
    }
    status, raw = await _fetch(
        "POST",
        url + _lease_path(lease_id) + "/uploads",
        headers,
        archive,
        64 * 1024,
        timeout=TRANSFER_SECONDS,
    )
    payload = _json(raw)
    if status != 201:
        raise _refused_with_message(status, payload, "upload")
    found = _field(payload, "upload", status, "upload").get("id")
    if not isinstance(found, str):
        raise ServerRefused(SERVER_ERROR, "the upload answer has no id", status=status)
    return found


async def run(url: str, token: str, lease_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """``POST .../exec``: the command, finished or still queued (the server's 202)."""
    status, payload = await _request(
        "POST",
        url + _lease_path(lease_id) + "/exec",
        token=token,
        body=body,
        timeout=EXEC_CALL_SECONDS,
        headers=await _secret(url, lease_id),
    )
    if status not in (200, 202):
        raise _refused_with_message(status, payload, "run")
    return _field(payload, "exec", status, "run")


async def wait_exec(url: str, token: str, lease_id: str, exec_id: str, wait: int) -> dict[str, Any]:
    """``GET .../exec/{id}?wait=``: the command once it ends or ``wait`` seconds pass."""
    path = _lease_path(lease_id) + "/exec/" + quote(exec_id, safe="") + f"?wait={int(wait)}"
    status, payload = await _request(
        "GET",
        url + path,
        token=token,
        timeout=EXEC_CALL_SECONDS,
        headers=await _secret(url, lease_id),
    )
    if status != 200:
        raise _refused(status, payload, "command")
    return _field(payload, "exec", status, "command")


async def collected(url: str, token: str, lease_id: str, exec_id: str) -> bytes:
    """``GET .../exec/{id}/collected``: the gzip tar of the paths the command named."""
    path = _lease_path(lease_id) + "/exec/" + quote(exec_id, safe="") + "/collected"
    headers = {
        "Accept": ARCHIVE_TYPE,
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
        **await _secret(url, lease_id),
    }
    status, raw = await _fetch(
        "GET", url + path, headers, None, MAX_ARCHIVE_BYTES, timeout=TRANSFER_SECONDS
    )
    if status != 200:
        raise _refused(status, _json(raw), "collect")
    return raw


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        return None


def _refused_with_message(status: int, payload: Any, operation: str) -> ServerRefused:
    """:func:`~.client._refused`, keeping the server's own sentence for a 4xx it explains.

    A refusal such as ``unsatisfiable`` names the fact no runner has; that sentence
    is what the agent passes on to the person. It is the server's text, bounded.
    """
    refused = _refused(status, payload, operation)
    error = payload.get("error") if isinstance(payload, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if 400 <= status < 500 and refused.status != 401 and isinstance(message, str):
        refused.args = (message[:500],)
    return refused


__all__ = [
    "ARCHIVE_TYPE",
    "MAX_ARCHIVE_BYTES",
    "change_lease",
    "collected",
    "end_lease",
    "get_lease",
    "list_compute",
    "list_leases",
    "request_lease",
    "run",
    "upload",
    "wait_exec",
]
