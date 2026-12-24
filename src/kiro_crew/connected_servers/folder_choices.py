"""Shared folders on connected Kiro Crew Servers, as chat environment choices.

A chat in a shared folder runs its agent on the folder's runner, in the folder,
like a chat on a runner pool (:mod:`.runner_session`), but in the folder's own
lease, which everyone the folder is shared with reaches, and in one of the
folder's sessions, which they can all open.

The composer's environment picker lists one row per folder the person may open
on each connected server (beside the server's pools, :mod:`.pool_choices`):
choosing it puts the chat in a new session of that folder. Opening a session
someone else started binds a new chat to that session instead
(``dashboard.handlers.connected_server_folders``).

A row's id names the server and the folder (``ps-<12 hex>_f-<id>``); the chat's
placement row keeps the folder's lease and the session (``lease``, ``session``)
once its first start has them.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from typing import Any, Optional

from kiro_crew.connected_servers import folder_client
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.session_environment import SessionEnvironmentUnavailable

logger = logging.getLogger(__name__)

#: The ``provider`` of a folder picker row and of a chat's recorded choice.
PROVIDER_ID = "connected_server_folder"
LIST_TIMEOUT_SECONDS = 4.0
#: The lease states in which a folder is on a runner.
PLACED_LEASE_STATES = ("active", "held")
_CHOICE_RE = re.compile(r"^(ps-[0-9a-f]{12})_(f-[a-z2-7]{16})$")
_SESSION_RE = re.compile(r"^fs-[a-z2-7]{16}$")


def choice_id(server_id: str, folder_id: str) -> str:
    return f"{server_id}_{folder_id}"


def parse_choice_id(value: object) -> Optional[tuple[str, str]]:
    """``(server_id, folder_id)`` for a folder picker id, or ``None`` for any other id."""
    if not isinstance(value, str):
        return None
    found = _CHOICE_RE.fullmatch(value)
    return (found.group(1), found.group(2)) if found else None


def is_session_key(value: object) -> bool:
    return isinstance(value, str) and bool(_SESSION_RE.fullmatch(value))


def folder_row(server: dict[str, str], folder: dict[str, Any]) -> Optional[dict[str, object]]:
    folder_id = folder.get("id")
    if not isinstance(folder_id, str) or folder.get("can_open") is False:
        return None
    row_id = choice_id(server["id"], folder_id)
    if parse_choice_id(row_id) is None:
        return None
    owner = folder.get("owner") if isinstance(folder.get("owner"), dict) else {}
    return {
        "id": row_id,
        "name": str(folder.get("name") or folder_id),
        "kind": str(folder.get("kind") or folder_client.KIND_FOLDER),
        "provider": PROVIDER_ID,
        "workdir": "",
        "server": server["name"],
        "server_id": server["id"],
        "folder_id": folder_id,
        # Where the folder's chats run: its pool, and the runner its lease is on now.
        "pool_name": str(folder.get("pool_name") or ""),
        "runner_name": (
            str(folder.get("runner_name") or "")
            if folder.get("lease_state") in PLACED_LEASE_STATES
            else ""
        ),
        "owner": (owner or {}).get("name") or "",
        "mine": bool(folder.get("mine")),
    }


async def _server_rows(server: dict[str, str]) -> list[dict[str, object]]:
    from kiro_crew.connected_servers import store

    conn = await asyncio.to_thread(store.connection, server["id"])
    if conn is None:
        return []
    try:
        found = await asyncio.wait_for(
            folder_client.list_folders(server["url"], conn.token), LIST_TIMEOUT_SECONDS
        )
    except (ServerRefused, asyncio.TimeoutError, OSError) as exc:
        logger.info("Kiro Crew Server %s: folders not listed: %s", server["id"], exc)
        return []
    rows = [folder_row(server, f) for f in found]
    return [r for r in rows if r is not None]


async def picker_rows() -> list[dict[str, object]]:
    """Every connected server's folders the person may open, under the pools' gates."""
    from kiro_crew.connected_servers import store
    from kiro_crew.connected_servers.flag import runner_pools_enabled
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("tunnel") or not runner_pools_enabled():
        return []
    servers = await asyncio.to_thread(store.servers)
    found = await asyncio.gather(*(_server_rows(s) for s in servers), return_exceptions=True)
    out: list[dict[str, object]] = []
    for server, rows in zip(servers, found):
        if isinstance(rows, BaseException):
            logger.warning("Kiro Crew Server %s: folders unreadable", server["id"], exc_info=rows)
            continue
        out.extend(rows)
    return out


async def prepare_folder_session(
    choices: Any, session_key: str, owner_key: str, choice_id_value: str
) -> Any:
    """The chat's folder lease, on a runner, and the folder session it talks in.

    The folder is opened (its lease resumed or started again), and the chat's
    session is the one its placement names, else a new session of the folder made
    now and recorded. A subagent shares its parent chat's session key space: it
    runs under its own key in the same lease, so the folder's list shows only the
    chats people started.
    """
    from kiro_crew.connected_servers import store
    from kiro_crew.connected_servers.runner_session import (
        PreparedRunnerSession,
        _token,
        _wait_placed,
    )

    parsed = parse_choice_id(choice_id_value)
    if parsed is None:
        raise SessionEnvironmentUnavailable("this chat's shared folder choice is not readable")
    server_id, folder_id = parsed
    row = await asyncio.to_thread(store.server, server_id)
    if row is None:
        raise SessionEnvironmentUnavailable(
            "the Kiro Crew Server this folder is on is no longer connected; "
            "connect it again in Settings > Session Environments"
        )
    token = await _token(server_id)
    placement = await asyncio.to_thread(choices.placement, owner_key)
    folder_session = placement.get("session", "")
    try:
        folder = await folder_client.open_folder(row["url"], token, folder_id)
        lease_id = str(folder.get("lease_id") or "")
        if not lease_id:
            raise SessionEnvironmentUnavailable(f"{row['name']} has no runner for this folder")
        created = False
        shared = folder.get("session")
        if owner_key == session_key and isinstance(shared, dict):
            # A shared session holds one chat: whoever opens it talks in that one.
            folder_session = str(shared.get("id") or "")
        if owner_key == session_key and not is_session_key(folder_session):
            # Untitled: the chat's name follows once it has one (:mod:`.shared_titles`).
            made = await folder_client.create_session(row["url"], token, folder_id)
            folder_session = str(made.get("id") or "")
            created = True
        if placement.get("lease") != lease_id or placement.get("session", "") != folder_session:
            await asyncio.to_thread(
                choices.set,
                owner_key,
                choice_id_value,
                PROVIDER_ID,
                placement={
                    **placement,
                    "server": server_id,
                    "folder": folder_id,
                    "lease": lease_id,
                    "session": folder_session,
                },
            )
        from kiro_crew.connected_servers import pool_client

        lease = await pool_client.get_lease(row["url"], token, lease_id)
        lease = await _wait_placed(row["url"], token, lease_id, lease, session_key)
    except ServerRefused as exc:
        raise SessionEnvironmentUnavailable(
            f"{row['name']} would not open this shared folder: {exc}"
        ) from exc
    if not is_session_key(folder_session):
        raise SessionEnvironmentUnavailable(
            "This subagent's parent chat has not started in its shared folder yet. Start "
            "the parent chat first."
        )
    pool_name = str(lease.get("pool_name") or folder.get("pool_name") or "")
    runner_name = str(lease.get("runner_name") or "")
    prepared = PreparedRunnerSession(
        server_id=server_id,
        server_name=row["name"],
        url=row["url"],
        lease_id=lease_id,
        session_key=session_key,
        pool_name=pool_name,
        profile_name=f"{folder.get('name') or folder_id} on {row['name']}",
        profile_id=choice_id_value,
        workspace=runner_name or pool_name,
        created=created,
        runner_name=runner_name,
    )
    # The parent chat talks in the folder session itself; a subagent in a key
    # derived from it, so the folder's other members join the chat, not its helpers.
    wire = (
        folder_session
        if owner_key == session_key
        else folder_session + "." + prepared.session_key_wire[2:14]
    )
    seed = ""
    if owner_key == session_key:
        seed = await _seed(row["url"], token, folder_id, folder_session)
    return replace(prepared, wire_key=wire, join=owner_key == session_key, seed=seed)


async def _seed(url: str, token: str, folder_id: str, session: str) -> str:
    """The turns people ran on their own computers that this session's runner lacks.

    A read that fails starts the chat without them rather than refusing it.
    """
    from kiro_crew.connected_servers import mirror

    try:
        entries = await asyncio.wait_for(
            folder_client.list_all_entries(url, token, folder_id, session), LIST_TIMEOUT_SECONDS
        )
    except (ServerRefused, asyncio.TimeoutError, OSError) as exc:
        logger.info("folder session %s: shared transcript not read: %s", session, exc)
        return ""
    return mirror.seed_text(mirror.pending_for_runner(entries))


__all__ = [
    "PROVIDER_ID",
    "choice_id",
    "folder_row",
    "is_session_key",
    "parse_choice_id",
    "picker_rows",
    "prepare_folder_session",
]
