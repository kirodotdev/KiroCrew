"""What an agent's ``runner_targets`` and ``runner_run`` calls do on a connected server.

``targets`` lists the pools the person may use and, per pool, the kinds of
machine in it (``arm64 · macOS 15``), how many are free, how many leases wait
and the typical wait: what the agent needs to pick a machine.

``run`` borrows a runner for one step, so an agent can work on a machine its
chat does not run on:

1. A runner this chat borrowed before for the same requirement and is still
   held for it (its lease's ``label`` names the chat and the requirement) is
   taken back, so its warm folder and caches are reused. Otherwise an ``aux``
   lease is asked for on the named pool, or on every pool that lends runners
   but the person's own desktops (the server's desktops' pool, which a step
   reaches only by naming it).
2. Once the lease is on a runner, the archive the tool packed (the chat's
   files) is sent, the command runs, and the ``collect`` paths come back as an
   archive the tool unpacks into the chat's folder.
   A chat that is itself on a runner has its files in its own lease: they are taken
   from there and what comes back is put there (:mod:`.chat_files`).
3. The runner is released: held for the pool's hold, so the next call reuses
   it, or ended when the call says ``keep: false``. When the sub-agent finishes,
   every runner it still borrows is ended (:func:`release_chat_borrows`).

Nothing is kept here between calls. A call that runs out of its wait answers
``waiting`` or ``running`` with a ``continue`` value; the next call that passes
it picks up the same lease and command.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.connected_servers import lease_secrets, pool_client
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.chat_files import ChatFiles, FilesUnavailable
from kiro_crew.connected_servers.client import ServerRefused

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 600
MAX_TIMEOUT_SECONDS = 1800
#: How long one call may wait in all (placement, the command, the transfers' turns).
DEFAULT_WAIT_SECONDS = 240
MAX_WAIT_SECONDS = 280
#: Between two reads of a lease that waits for a runner.
LEASE_POLL_SECONDS = 2.0
#: The longest single wait the server takes for a command.
SERVER_WAIT_SECONDS = 55
LABEL_PREFIX = "Borrowed by a chat"
_PLACED = ("active", "held")
_WAITING = ("waiting", "starting")
_OVER = ("ended", "failed")


@dataclass(frozen=True)
class RunRequest:
    command: str
    requires: dict[str, Any] = field(default_factory=dict)
    pool: str = ""
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    wait_seconds: int = DEFAULT_WAIT_SECONDS
    archive: bytes = b""
    collect: tuple[str, ...] = ()
    keep: bool = True
    resume: str = ""
    #: The files of a chat on a runner, in place of ``archive``.
    chat: Optional[ChatFiles] = None


def chat_label_prefix(session_key: str) -> str:
    """What every label of a runner ``session_key`` borrowed starts with."""
    chat = hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:10]
    return f"{LABEL_PREFIX} {chat}."


def label_for(session_key: str, requires: dict[str, Any], pool: str) -> str:
    """The lease label that ties a borrowed runner to one chat and one requirement."""
    need = json.dumps({"requires": requires, "pool": pool}, sort_keys=True)
    kind = hashlib.sha256(need.encode("utf-8")).hexdigest()[:8]
    return chat_label_prefix(session_key) + kind


def facts_text(facts: Any) -> str:
    """``arm64 · macOS 15.1 · 10 CPU · 32 GB`` from a runner's facts."""
    from kiro_crew.kirocrew_server.pools.model import OS_NAMES

    if not isinstance(facts, dict):
        return "unknown"
    parts = [str(facts.get("arch") or "")]
    os_name = str(facts.get("os") or "")
    version = str(facts.get("os_version") or "")
    parts.append(f"{OS_NAMES.get(os_name, os_name)} {version}".strip())
    if facts.get("cpu"):
        parts.append(f"{facts['cpu']} CPU")
    memory = facts.get("memory_gb")
    if isinstance(memory, (int, float)) and memory:
        parts.append(f"{memory:g} GB")
    if facts.get("gpu"):
        parts.append(f"{facts['gpu']} GPU")
    return " · ".join(p for p in parts if p) or "unknown"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _pool_row(pool: dict[str, Any]) -> dict[str, Any]:
    aux = _dict(pool.get("aux"))
    hold = _dict(pool.get("hold"))
    raw_targets = pool.get("targets")
    targets: list[Any] = raw_targets if isinstance(raw_targets, list) else []
    return {
        "pool": pool.get("name"),
        "pool_id": pool.get("id"),
        "lends_runners": bool(aux.get("enabled", True)),
        # The person's own connected desktops (the server's desktops' pool).
        "desktop": pool.get("desktop") is True,
        "free": pool.get("free"),
        "waiting": pool.get("waiting"),
        "typical_wait_seconds": pool.get("typical_wait_seconds"),
        "hold_minutes": hold.get("minutes"),
        "requires": pool.get("requires") or {},
        "machines": [
            {
                "kind": facts_text(t.get("facts")),
                "facts": t.get("facts"),
                "runners": t.get("runners"),
                "free": t.get("free"),
            }
            for t in targets
            if isinstance(t, dict)
        ],
    }


async def targets(url: str, token: str) -> list[dict[str, Any]]:
    """Every pool the person may use, as the agent reads it."""
    return [_pool_row(p) for p in await pool_client.list_compute(url, token)]


Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class _Run:
    def __init__(
        self,
        url: str,
        token: str,
        request: RunRequest,
        label: str,
        clock: Clock,
        sleep: Sleep,
    ) -> None:
        self.url, self.token, self.request, self.label = url, token, request, label
        self.clock, self.sleep = clock, sleep
        self.deadline = clock() + max(1, min(request.wait_seconds, MAX_WAIT_SECONDS))

    def left(self) -> float:
        return self.deadline - self.clock()

    async def _pools(self) -> list[str]:
        pools = await pool_client.list_compute(self.url, self.token)
        wanted = self.request.pool.strip()
        if wanted:
            match = [p for p in pools if wanted in (p.get("id"), p.get("name"))]
            if not match:
                raise _Stop("pool_not_found", f"No pool named {wanted} that you may use.")
            return [str(match[0]["id"])]
        # The person's own desktops only when named: a step sent there runs on
        # their computer, which this gateway may well be.
        lending = [
            str(p["id"])
            for p in pools
            if isinstance(p.get("id"), str)
            and p.get("desktop") is not True
            and (not isinstance(p.get("aux"), dict) or p["aux"].get("enabled", True))
        ]
        if not lending:
            raise _Stop("no_pools", "No pool you may use lends runners to chats.")
        return lending[:8]

    async def _held(self) -> Optional[dict[str, Any]]:
        for lease in await pool_client.list_leases(self.url, self.token, "held"):
            if lease.get("label") == self.label and lease.get("kind") == "aux":
                if lease.get("needs_secret") and not await asyncio.to_thread(
                    lease_secrets.recall, self.url, str(lease["id"])
                ):
                    continue
                try:
                    return await pool_client.change_lease(
                        self.url, self.token, str(lease["id"]), "resume"
                    )
                except ServerRefused:
                    continue
        return None

    async def lease(self) -> dict[str, Any]:
        resumed = self.request.resume.partition("/")[0]
        if resumed:
            return await pool_client.get_lease(self.url, self.token, resumed)
        held = await self._held()
        if held is not None:
            return held
        body: dict[str, Any] = {
            "kind": "aux",
            "pools": await self._pools(),
            "label": self.label,
        }
        chat = self.request.chat
        if chat is not None and chat.url == self.url:
            # It ends with the chat that borrowed it, even with this computer off.
            body["parent_id"] = chat.lease_id
        if self.request.requires:
            body["requires"] = self.request.requires
        return await pool_client.request_lease(self.url, self.token, body)

    async def placed(self, lease: dict[str, Any]) -> dict[str, Any]:
        """The lease once it is on a runner, or as it stands when the wait runs out."""
        while str(lease.get("state")) in _WAITING and self.left() > LEASE_POLL_SECONDS:
            await self.sleep(LEASE_POLL_SECONDS)
            lease = await pool_client.get_lease(self.url, self.token, str(lease["id"]))
        return lease

    async def command(self, lease_id: str) -> dict[str, Any]:
        resumed = self.request.resume.partition("/")[2]
        if resumed:
            return await self._wait(lease_id, resumed, {})
        body: dict[str, Any] = {
            "command": self.request.command,
            "timeout_seconds": max(1, min(self.request.timeout_seconds, MAX_TIMEOUT_SECONDS)),
            "wait_seconds": int(max(0, min(SERVER_WAIT_SECONDS, self.left() - 5))),
        }
        archive, chat = self.request.archive, self.request.chat
        if chat is not None and chat.sent:
            archive = await chat.take()
            body["wait_seconds"] = int(max(0, min(SERVER_WAIT_SECONDS, self.left() - 5)))
        if archive:
            body["upload_id"] = await pool_client.upload(self.url, self.token, lease_id, archive)
        if self.request.collect:
            body["collect"] = list(self.request.collect)
        found = await pool_client.run(self.url, self.token, lease_id, body)
        return await self._wait(lease_id, str(found["id"]), found)

    async def _wait(self, lease_id: str, exec_id: str, found: dict[str, Any]) -> dict[str, Any]:
        while found.get("state") in (None, "queued") and self.left() > 5:
            wait = int(min(SERVER_WAIT_SECONDS, self.left() - 5))
            found = await pool_client.wait_exec(self.url, self.token, lease_id, exec_id, wait)
        return found


class _Stop(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _runner(lease: dict[str, Any]) -> dict[str, Any]:
    return {"name": lease.get("runner_name"), "kind": facts_text(lease.get("runner_facts"))}


async def run(
    url: str,
    token: str,
    request: RunRequest,
    label: str,
    *,
    clock: Clock,
    sleep: Sleep = asyncio.sleep,
) -> dict[str, Any]:
    """Borrow a runner, run one command there and give the runner back; the outcome."""
    job = _Run(url, token, request, label, clock, sleep)
    try:
        lease = await job.placed(await job.lease())
    except _Stop as stop:
        return {"status": "refused", "code": stop.code, "message": str(stop)}
    lease_id = str(lease["id"])
    state = str(lease.get("state"))
    if state in _OVER:
        return {
            "status": "refused",
            "code": "lease_ended",
            "message": lease.get("detail") or "The borrowed runner was let go.",
        }
    if state not in _PLACED:
        return {
            "status": "waiting",
            "lease_id": lease_id,
            "continue": lease_id,
            "message": "No runner is free yet; call again with continue to keep waiting.",
        }
    try:
        found = await job.command(lease_id)
    except FilesUnavailable as exc:
        # Nothing runs there: the runner goes back, and the reason to the agent.
        await _give_back(url, token, lease_id, request.keep)
        return {"status": "refused", "code": "files_unavailable", "message": str(exc)}
    out: dict[str, Any] = {
        "lease_id": lease_id,
        "exec_id": found.get("id"),
        "runner": _runner(lease),
        "state": found.get("state"),
    }
    if found.get("state") == "queued":
        out["status"] = "running"
        out["continue"] = f"{lease_id}/{found.get('id')}"
        out["message"] = "Still running; call again with continue to keep waiting."
        return out
    out.update(
        status="done" if found.get("state") == "done" else "failed",
        exit_code=found.get("exit_code"),
        output=found.get("output") or "",
        detail=found.get("detail") or "",
    )
    if isinstance(found.get("collected_bytes"), int):
        archive = await pool_client.collected(url, token, lease_id, str(found["id"]))
        if request.chat is None:
            out["collected"] = base64.b64encode(archive).decode("ascii")
        else:
            try:
                await request.chat.put_back(archive)
                out[contract.CHAT_FILES_BACK] = True
            except FilesUnavailable as exc:
                out["bring_back_error"] = str(exc)
    out.update(await _give_back(url, token, lease_id, request.keep))
    return out


async def _give_back(url: str, token: str, lease_id: str, keep: bool) -> dict[str, Any]:
    """Release the borrowed runner; what the answer says about it."""
    try:
        if keep:
            after = await pool_client.change_lease(url, token, lease_id, "release", {"hold": True})
            return {"held_until": after.get("hold_until")}
        await pool_client.end_lease(url, token, lease_id)
        return {}
    except ServerRefused:
        # The command's outcome stands. The lease stays as it is: the next call
        # with the same requirement takes it back, or the person releases it.
        return {"release_failed": True}


async def end_chat_borrows(url: str, token: str, session_key: str) -> int:
    """End every runner ``session_key`` still borrows on one server; how many ended.

    Waiting, active and held alike: the chat is done, so a hold kept for its next
    step only keeps a runner from someone else.
    """
    prefix = chat_label_prefix(session_key)
    ended = 0
    for lease in await pool_client.list_leases(url, token):
        label = str(lease.get("label") or "")
        if lease.get("kind") != "aux" or not label.startswith(prefix):
            continue
        try:
            await pool_client.end_lease(url, token, str(lease.get("id") or ""))
        except ServerRefused:
            continue
        ended += 1
    return ended


def _signed_in_servers() -> list[tuple[str, str, str]]:
    """``(name, url, token)`` of each connected server this computer is signed in to."""
    from kiro_crew.connected_servers import store

    out = []
    for row in store.servers():
        conn = store.connection(row["id"])
        if conn is not None:
            out.append((row["name"], row["url"], conn.token))
    return out


async def release_chat_borrows(session_key: str) -> int:
    """End what ``session_key`` borrowed on every connected server (best effort).

    Called when a sub-agent finishes (``subagent_manager.run_lifecycle``), so the
    runners its steps kept held go back to the pool at once.
    """
    if not session_key:
        return 0
    try:
        servers = await asyncio.to_thread(_signed_in_servers)
    except Exception:  # noqa: BLE001 -- an unreadable config borrows nothing
        logger.info("could not read the connected servers", exc_info=True)
        return 0
    ended = 0
    for name, url, token in servers:
        try:
            ended += await end_chat_borrows(url, token, session_key)
        except Exception:  # noqa: BLE001 -- one unreachable server never stops the rest
            logger.info("could not release the runners borrowed on %s", name, exc_info=True)
    return ended


#: Releases in flight, kept so the loop does not drop one before it finishes.
_RELEASING: set["asyncio.Future[int]"] = set()


def release_chat_borrows_soon(session_key: str) -> None:
    """:func:`release_chat_borrows` in the background: a finishing sub-agent never waits on it.

    Only while the live config names a connected server, so a gateway with none
    (or a process with no config watcher) schedules nothing.
    """
    from kiro_crew.config import live

    config = live.snapshot()
    if not session_key or config is None or not config.connected_servers.servers:
        return
    task = asyncio.ensure_future(release_chat_borrows(session_key))
    _RELEASING.add(task)
    task.add_done_callback(_RELEASING.discard)


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_WAIT_SECONDS",
    "LABEL_PREFIX",
    "MAX_TIMEOUT_SECONDS",
    "MAX_WAIT_SECONDS",
    "RunRequest",
    "chat_label_prefix",
    "end_chat_borrows",
    "facts_text",
    "label_for",
    "release_chat_borrows",
    "release_chat_borrows_soon",
    "run",
    "targets",
]
