"""Shared folders and shared sessions: work on a runner pool several people open together.

A shared session is one chat shared on its own. It is kept as a folder record of
kind ``session`` that holds exactly that chat, so everything below (its lease, who
may open it, the channel's rule) is the same; what differs is that it takes no
second chat, and that lists, lease labels and the audit log call it a session.

A folder is a record (:mod:`.store_folders`) and a ``workspace`` lease that holds
its files on a pool runner, where the runner's session host runs its agents
(``sandboxes.session_host``). Opening a folder makes sure that lease is live:
a held or parked lease is resumed, and an ended one is replaced by a new lease
on the folder's pool, asked for in the folder owner's name, since the lease is
what a pool counts against a person. Its files went with the old lease unless a
snapshot kept them.

Who may open a folder is its owner and everyone it is shared with, a member, a
group, or an email nobody had signed in with when it was shared (whoever later
signs in with it verified), read at every call: removing a share or disabling a member refuses their
next attach and their next frame, and a change of shares shuts out whoever is
attached and may not open it any more (:func:`recheck_attached`). Admins manage a
folder's shares and may delete it, but do not open it unless it is shared with
them.

The session channel (``pools.session_channel``) asks :func:`admit_for` who may
attach to a lease and which frames go through. For a folder's lease: anyone who
may open the folder, and only frames naming one of the folder's sessions (or a helper
of one, ``<session>.<helper>``, which a chat's subagents run under), so a client
cannot start a session the folder's list does not show. Every
``session/prompt`` is counted in the session's index and audited. Any other
lease keeps the channel's own rule (its owner only).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import compute_groups
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_HELD,
    LEASE_PARKED,
    LEASE_SAVING,
    LEASE_WORKSPACE,
    RunnerLease,
)
from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER, Member
from kiro_crew.kirocrew_server.store_accounts import valid_email
from kiro_crew.kirocrew_server.store_folders import GRANTEE_EMAIL, KIND_SESSION, Folder

logger = logging.getLogger(__name__)

#: The longest folder name and session title.
MAX_NAME = 64
MAX_TITLE = 120
#: How many shares one folder keeps.
MAX_SHARES = 200
LEASE_LABEL_PREFIX = "Folder "
SESSION_LEASE_LABEL_PREFIX = "Session "
#: What each audited folder action is called when the record is a shared session.
SESSION_ACTIONS = {
    "folder.create": "shared_session.create",
    "folder.rename": "shared_session.rename",
    "folder.delete": "shared_session.delete",
    "folder.share": "shared_session.share",
    "folder.unshare": "shared_session.unshare",
    "folder.lease": "shared_session.lease",
    "folder.turn": "shared_session.turn",
}
_PROMPT = "session/prompt"
#: A helper (a subagent) of a folder session runs under ``<session>.<this>``.
_HELPER_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")


class FolderError(Exception):
    """A folder call the server refuses; ``status`` and ``code`` for the API."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# -- who may do what (each runs under the store) ------------------------------------------


def may_open(store: Any, folder: Folder, member: Member) -> bool:
    """Whether ``member`` may open ``folder``: its owner or someone it is shared with,
    by member id, by the email they signed in with verified, or through a group."""
    if not member.is_active:
        return False
    if folder.owner_id == member.id:
        return True
    named = {(s.grantee_type, s.grantee) for s in store.folder_shares(folder.id)}
    if (GRANTEE_MEMBER, member.id) in named:
        return True
    email = member.verified_email.lower()
    if email and (GRANTEE_EMAIL, email) in named:
        return True
    return any((GRANTEE_GROUP, key) in named for key in member.group_keys)


def may_manage(folder: Folder, member: Member) -> bool:
    """Whether ``member`` may rename, share or delete ``folder``: its owner or an admin."""
    return member.is_active and (folder.owner_id == member.id or member.is_admin)


def visible(store: Any, folder_id: str, member: Member) -> Optional[Folder]:
    """``folder_id`` when ``member`` may open or manage it, else ``None`` (answered 404)."""
    folder = store.folder(folder_id) if ids.FOLDER_ID_RE.fullmatch(folder_id) else None
    if folder is None:
        return None
    if may_open(store, folder, member) or may_manage(folder, member):
        return folder
    return None


def audit(ctx: ServerContext, actor: Member, action: str, folder: Folder, **detail: Any) -> None:
    """Record ``action`` on ``folder``, in a shared session's words when it is one."""
    if folder.kind == KIND_SESSION:
        action = SESSION_ACTIONS[action]
    ctx.audit(actor, action, folder.id, **detail)


# -- views ---------------------------------------------------------------------------------


def person(store: Any, member_id: str) -> dict[str, Any]:
    """``{id, name, email}`` of a member, blank when there is none (runs under the store)."""
    found = store.member(member_id) if member_id else None
    if found is None:
        return {"id": member_id, "name": "", "email": ""}
    return {"id": found.id, "name": found.name, "email": found.verified_email}


def view(ctx: ServerContext, folder: Folder, member: Member) -> dict[str, Any]:
    """A folder as its API shows it to ``member`` (runs under the store)."""
    store = ctx.store
    pool = store.pool(folder.pool_id)
    lease: Optional[RunnerLease] = store.runner_lease(folder.lease_id) if folder.lease_id else None
    runner = store.runner(lease.runner_id) if lease is not None and lease.runner_id else None
    out: dict[str, Any] = {
        "id": folder.id,
        "kind": folder.kind,
        "name": folder.name,
        "owner": person(store, folder.owner_id),
        "mine": folder.owner_id == member.id,
        "can_manage": may_manage(folder, member),
        "can_open": may_open(store, folder, member),
        "pool_id": folder.pool_id,
        "pool_name": (
            pool.name if pool is not None else compute_groups.target_name(store, folder.pool_id)
        ),
        "lease_id": lease.id if lease is not None and lease.live else None,
        "lease_state": lease.state if lease is not None else None,
        "runner_name": runner.name if runner is not None else None,
        "created_at": folder.created_at,
        "updated_at": folder.updated_at,
        "session": None,
    }
    if folder.kind == KIND_SESSION:
        session = next(iter(store.folder_sessions(folder.id, 1)), None)
        out["session"] = session_view(store, session) if session is not None else None
    if out["can_manage"]:
        out["shares"] = shares_view(store, folder)
    return out


def shares_view(store: Any, folder: Folder) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for share in store.folder_shares(folder.id):
        row: dict[str, Any] = {"type": share.grantee_type, "id": share.grantee}
        if share.grantee_type == GRANTEE_MEMBER:
            who = person(store, share.grantee)
            row["name"], row["email"] = who["name"], who["email"]
        out.append(row)
    return out


def session_view(store: Any, session: Any) -> dict[str, Any]:
    view = dict(session.to_public())
    view["created_by"] = person(store, session.created_by)
    view["last_sender"] = person(store, session.last_sender) if session.last_sender else None
    return view


# -- changes (each runs under the store) ---------------------------------------------------


def resolve_shares(store: Any, folder: Folder, raw: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """``raw`` share rows as ``(type, grantee)`` pairs.

    An email names the active members who signed in with it verified, or, when
    nobody has yet, stays an email share for whoever does.
    """
    out: list[tuple[str, str]] = []
    for row in raw:
        kind, grantee = str(row["type"]), str(row["id"]).strip()
        if kind == GRANTEE_EMAIL:
            email = grantee.lower()
            matches = [m for m in store.members_by_email(email) if m.is_active]
            if matches:
                out.extend((GRANTEE_MEMBER, m.id) for m in matches)
            elif valid_email(email):
                # Nobody has signed in as them yet: they get it when they do.
                out.append((GRANTEE_EMAIL, email))
            else:
                raise FolderError(400, "invalid_share", f"{grantee} is not an email.")
            continue
        if kind == GRANTEE_MEMBER:
            if not ids.MEMBER_ID_RE.fullmatch(grantee) or store.member(grantee) is None:
                raise FolderError(400, "unknown_person", f"No member {grantee}.")
        elif kind != GRANTEE_GROUP or ":" not in grantee:
            raise FolderError(400, "invalid_share", "A group is named provider:group.")
        out.append((kind, grantee))
    # Sharing a folder with its owner says nothing.
    out = [s for s in dict.fromkeys(out) if s != (GRANTEE_MEMBER, folder.owner_id)]
    if len(out) > MAX_SHARES:
        raise FolderError(400, "too_many_shares", f"A folder is shared with at most {MAX_SHARES}.")
    return out


# -- the folder's lease --------------------------------------------------------------------

_OPEN_LOCKS: dict[str, asyncio.Lock] = {}


def _lock(folder_id: str) -> asyncio.Lock:
    lock = _OPEN_LOCKS.get(folder_id)
    if lock is None:
        lock = _OPEN_LOCKS[folder_id] = asyncio.Lock()
    return lock


async def ensure_lease(
    ctx: ServerContext, leases: Any, folder: Folder, actor: Member
) -> tuple[Folder, RunnerLease]:
    """The folder's live lease: resumed when held or parked, asked for anew when gone.

    One open at a time per folder (in this process), so two people opening a
    folder whose lease ended get one new lease between them.
    """
    store = ctx.store
    async with _lock(folder.id):
        current = await store.call(store.folder, folder.id)
        if current is None:
            raise FolderError(404, "not_found", "No such folder.")
        folder = current
        found = await store.call(store.runner_lease, folder.lease_id) if folder.lease_id else None
        if found is not None and found.live:
            if found.state in (LEASE_HELD, LEASE_PARKED, LEASE_SAVING):
                return folder, await leases.resume(found, actor)
            return folder, found
        owner = await store.call(store.member, folder.owner_id)
        if owner is None or not owner.is_active:
            raise FolderError(
                409,
                "owner_inactive",
                "This folder's owner can no longer use the server, so it cannot start again.",
            )
        made = await leases.request(
            owner,
            kind=LEASE_WORKSPACE,
            pools=[folder.pool_id],
            label=(
                SESSION_LEASE_LABEL_PREFIX if folder.kind == KIND_SESSION else LEASE_LABEL_PREFIX
            )
            + folder.name,
            # Everyone the folder is shared with opens it: ``admit_for`` is its rule.
            with_secret=False,
        )
        updated = await store.call(store.update_folder, folder.id, lease_id=made.lease.id)
        await store.call(
            audit,
            ctx,
            actor,
            "folder.lease",
            folder,
            lease=made.lease.id,
            pool=folder.pool_id,
        )
        return updated or folder, made.lease


# -- the session channel's rule ------------------------------------------------------------


async def recheck_attached(ctx: ServerContext, leases: Any, folder: Folder) -> None:
    """Tell the clients attached to ``folder``'s lease that may not open it."""
    store = ctx.store
    lease = await store.call(store.runner_lease, folder.lease_id) if folder.lease_id else None
    if lease is not None:
        await leases.sessions.recheck(lease)


def admit_for(ctx: ServerContext, fallback: Any) -> Any:
    """The session channel's ``admit``: folder members for a folder's lease, else ``fallback``."""

    async def admit(lease: RunnerLease, member: Member, frame: Optional[dict[str, Any]]) -> bool:
        store = ctx.store
        folder = await store.call(store.folder_for_lease, lease.id)
        if folder is None:
            return bool(await fallback(lease, member, frame))
        if not await store.call(may_open, store, folder, member):
            return False
        if frame is None:
            return True
        # One Kiro Crew serves a whole lease and holds the sign-in of whoever last
        # prompted it, so a folder several people open never gets one.
        frame.pop(contract.FIELD_CREW, None)
        if frame.get("type") == contract.TYPE_CREW:
            return False
        key = frame.get("session")
        base, _, helper = key.partition(".") if isinstance(key, str) else ("", "", "")
        session = (
            await store.call(store.folder_session, base)
            if ids.FOLDER_SESSION_RE.fullmatch(base)
            and (not helper or _HELPER_RE.fullmatch(helper))
            else None
        )
        if session is None or session.folder_id != folder.id:
            return False
        msg = frame.get("msg")
        if not helper and isinstance(msg, dict) and msg.get("method") == _PROMPT:
            await store.call(store.note_folder_turn, session.id, member.id)
            await store.call(audit, ctx, member, "folder.turn", folder, session=session.id)
        return True

    return admit


__all__ = [
    "FolderError",
    "LEASE_LABEL_PREFIX",
    "MAX_NAME",
    "MAX_SHARES",
    "MAX_TITLE",
    "SESSION_ACTIONS",
    "SESSION_LEASE_LABEL_PREFIX",
    "admit_for",
    "audit",
    "ensure_lease",
    "may_manage",
    "may_open",
    "resolve_shares",
    "session_view",
    "shares_view",
    "view",
    "visible",
]
