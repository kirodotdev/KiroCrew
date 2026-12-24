"""This computer runs its person's own work for the Kiro Crew Servers it connected.

A connected server keeps a *desktops' pool* (``kirocrew_server.pools.desktop_pool``):
when the person, or their agent, sends a chat or a step to
"your desktop" (picks that pool in the session environment picker or names it to
``runner_run``), the server places the lease on one of the person's own
connected desktops, and this module is what serves it here. It is on for every
connected server until the person turns it off on that server's card
(``connected_servers.desktop_runner_off``).

For each server it runs for, :class:`DesktopRunners` registers this computer
with the person's member token (``POST /api/v1/me/desktops``, named for this
machine), keeps the runner token it gets in the secrets vault
(``connected-server-desktop.<server id>``, rotated there too, never in a file),
and runs the pool runner agent (:class:`~kiro_crew.kirocrew_server.sandboxes.runner_agent.RunnerAgent`)
in this gateway: it long-polls the server and runs each lease's commands and
agent sessions as this person, in a folder per lease under
``<data home>/connected-servers/<server id>/desktop``. Only leases the same person
asked for ever reach it: the server places no one else's lease on a member's
desktop.

Turning it off, disconnecting the server, or Session Environments being off
stops the agent; the first two also remove the desktop on the server
(``DELETE /api/v1/me/desktops/{id}``), which ends its leases there.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import platform
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from kiro_crew.connected_servers.client import API_PREFIX, ServerRefused, _refused, _request

logger = logging.getLogger(__name__)

VAULT_PREFIX = "connected-server-desktop."
#: Leases this computer holds at once for one server.
CAPACITY = 2
#: How often the service checks settings and sign-ins with nothing waking it.
RECONCILE_SECONDS = 60.0
#: How long a registration the server refused waits before it is asked again.
RETRY_SECONDS = 300.0
#: How long an agent that ended on its own waits before it starts again.
RESTART_SECONDS = 30.0
_NAME_BAD = re.compile(r"[^A-Za-z0-9._-]+")

STATE_OFF = "off"
STATE_STARTING = "starting"
STATE_READY = "ready"
STATE_FAILED = "failed"
#: Why it is not running although it is on: Session Environments is off here.
STATE_FEATURE_OFF = "feature_off"
#: It is on but the server has no sign-in here.
STATE_SIGNED_OUT = "signed_out"


@dataclass(frozen=True)
class Registration:
    """This computer's desktop runner on one server. ``repr`` never shows the token."""

    runner_id: str
    runner_token: str
    name: str

    def __repr__(self) -> str:
        return f"Registration(runner_id={self.runner_id!r}, name={self.name!r})"


# -- settings and the vault (blocking) -------------------------------------------------


def _vault() -> Any:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    return SecretVault(config_dir())


def vault_name(server_id: str) -> str:
    return VAULT_PREFIX + server_id


def is_on(server_id: str) -> bool:
    """Whether this computer runs work for ``server_id`` (on unless turned off)."""
    from kiro_crew.config.loader import KiroCrewConfig

    return server_id not in KiroCrewConfig.load().connected_servers.desktop_runner_off


def set_on(server_id: str, on: bool) -> None:
    """Turn running work here for ``server_id`` on or off, under the config lock."""
    from kiro_crew.config.loader import update_config_locked
    from kiro_crew.config.sections_connected_servers import desktop_runner_off_ids

    def mutate(current: dict) -> Optional[dict]:
        section = current.get("connected_servers")
        if not isinstance(section, dict):
            section = current["connected_servers"] = {}
        off = desktop_runner_off_ids(section.get("desktop_runner_off"))
        wanted = [s for s in off if s != server_id] + ([] if on else [server_id])
        if wanted == off and "desktop_runner_off" in section:
            return None
        section["desktop_runner_off"] = wanted
        return current

    update_config_locked(mutate=mutate)


def forget_setting(server_id: str) -> None:
    """Drop ``server_id`` from the off list (it was disconnected)."""
    set_on(server_id, True)


class RegistrationUnreadable(Exception):
    """The vault did not say whether this computer is registered."""


def registration(server_id: str) -> Optional[Registration]:
    """The stored registration, or ``None`` when there is none.

    Registering again ends every chat the desktop holds, so a vault that cannot be
    read now is :class:`RegistrationUnreadable`, never "none".
    """
    try:
        value = _vault().get(vault_name(server_id))
    except Exception as exc:  # noqa: BLE001 - whatever the vault raises: disk, key, store
        raise RegistrationUnreadable(type(exc).__name__) from exc
    if value is None:
        return None
    try:
        doc = json.loads(value.reveal())
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    runner_id, token = doc.get("runner_id"), doc.get("runner_token")
    if not isinstance(runner_id, str) or not isinstance(token, str) or not token.startswith("pcr_"):
        return None
    return Registration(runner_id, token, str(doc.get("name") or ""))


def keep_registration(server_id: str, reg: Registration) -> None:
    _vault().set_sync(
        vault_name(server_id),
        json.dumps(
            {"runner_id": reg.runner_id, "runner_token": reg.runner_token, "name": reg.name}
        ),
    )


def forget_registration(server_id: str) -> None:
    with contextlib.suppress(Exception):
        _vault().delete_sync(vault_name(server_id))


def desktop_name() -> str:
    """What the server and the person's other clients call this computer.

    The machine's name; a gateway with a data home of its own (a second
    install, a worktree) adds a short mark of it, so two gateways on one
    machine do not replace each other's registration.
    """
    from kiro_crew.config.paths import _default_home, config_dir

    base = _NAME_BAD.sub("-", platform.node() or "").strip("-._")[:40] or "desktop"
    if not base[0].isalnum():
        base = "desktop-" + base
    home = config_dir()
    with contextlib.suppress(OSError):
        if home.resolve() != _default_home().resolve():
            mark = hashlib.sha256(str(home.resolve()).encode("utf-8")).hexdigest()[:6]
            return f"{base}-{mark}"
    return base


def state_dir(server_id: str) -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / "connected-servers" / server_id / "desktop"


# -- the server ------------------------------------------------------------------------


async def register(url: str, member_token: str, facts: dict[str, Any]) -> Registration:
    """``POST /api/v1/me/desktops``: this computer, as the member's own runner."""
    from kiro_crew import __version__

    name = desktop_name()
    status, payload = await _request(
        "POST",
        url + API_PREFIX + "/me/desktops",
        token=member_token,
        body={
            "name": name,
            "capacity": CAPACITY,
            "facts": facts,
            "info": {"version": __version__, "platform": platform.system().lower()},
        },
    )
    if status != 201:
        raise _refused(status, payload, "desktop registration")
    desktop = payload.get("desktop") if isinstance(payload, dict) else None
    token = payload.get("runner_token") if isinstance(payload, dict) else None
    runner_id = desktop.get("id") if isinstance(desktop, dict) else None
    if not isinstance(runner_id, str) or not isinstance(token, str) or not token:
        raise ServerRefused("SERVER_ERROR", "the desktop registration answer is malformed")
    return Registration(runner_id, token, name)


async def unregister(url: str, member_token: str, runner_id: str) -> None:
    """``DELETE /api/v1/me/desktops/{id}``; a desktop already gone is fine."""
    status, payload = await _request(
        "DELETE",
        url + API_PREFIX + "/me/desktops/" + quote(runner_id, safe=""),
        token=member_token,
    )
    if status not in (200, 404):
        raise _refused(status, payload, "desktop removal")


# -- the service -----------------------------------------------------------------------


@dataclass
class _Running:
    task: "asyncio.Task[int]"
    agent: Any
    runner_id: str


class DesktopRunners:
    """The runner agents this gateway runs, one per server it runs work for."""

    def __init__(self) -> None:
        self._running: dict[str, _Running] = {}
        self._status: dict[str, tuple[str, str]] = {}
        self._retry_at: dict[str, float] = {}
        #: Servers whose stored registration the server refused: register afresh.
        self._stale: set[str] = set()
        self._kick = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()

    # -- reading ---------------------------------------------------------------------------
    def status(self, server_id: str) -> dict[str, Any]:
        """``{state, detail}`` for the server's card."""
        state, detail = self._status.get(server_id, (STATE_OFF, ""))
        return {"state": state, "detail": detail}

    # -- lifecycle -------------------------------------------------------------------------
    def begin(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._loop())

    def kick(self, server_id: str = "") -> None:
        """Look again now; for ``server_id``, without waiting out a retry."""
        if server_id:
            self._retry_at.pop(server_id, None)
        self._kick.set()

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        for server_id in list(self._running):
            await self._stop(server_id)

    async def _loop(self) -> None:
        while True:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad pass must not end the service
                logger.exception("desktop runners: reconcile failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._kick.wait(), RECONCILE_SECONDS)
            self._kick.clear()

    async def reconcile(self) -> None:
        """Run an agent for each server that should have one, and only those."""
        async with self._lock:
            await self._reconcile()

    async def _reconcile(self) -> None:
        from kiro_crew.connected_servers import store
        from kiro_crew.connected_servers.flag import runner_pools_enabled

        rows = await asyncio.to_thread(store.servers)
        feature = await asyncio.to_thread(runner_pools_enabled)
        wanted: dict[str, dict[str, str]] = {}
        for row in rows:
            sid = row["id"]
            on = await asyncio.to_thread(is_on, sid)
            if not on:
                self._status[sid] = (STATE_OFF, "")
                await self._stop(sid)
                await self._leave(row)
                continue
            if not feature:
                self._status[sid] = (STATE_FEATURE_OFF, "")
                await self._stop(sid)
                continue
            wanted[sid] = row
        for sid in list(self._running):
            if sid not in wanted:
                await self._stop(sid)
        listed = {r["id"] for r in rows}
        for sid in list(self._status):
            if sid not in listed:
                self._status.pop(sid, None)
        for sid, row in wanted.items():
            running = self._running.get(sid)
            if running is not None and not running.task.done():
                continue
            if running is not None:
                self._running.pop(sid, None)
            await self._start(row)

    async def _start(self, row: dict[str, str]) -> None:
        from kiro_crew.connected_servers import store

        sid, url = row["id"], row["url"]
        loop = asyncio.get_running_loop()
        if self._retry_at.get(sid, 0.0) > loop.time():
            return
        conn = await asyncio.to_thread(store.connection, sid)
        if conn is None:
            self._status[sid] = (STATE_SIGNED_OUT, "")
            return
        self._status[sid] = (STATE_STARTING, "")
        if sid in self._stale:
            self._stale.discard(sid)
            await asyncio.to_thread(forget_registration, sid)
        try:
            reg = await asyncio.to_thread(registration, sid)
        except RegistrationUnreadable as exc:
            logger.warning("desktop runners: the registration for %s is unreadable: %s", sid, exc)
            self._status[sid] = (STATE_FAILED, "unreadable")
            self._retry_at[sid] = loop.time() + RETRY_SECONDS
            return
        facts = await asyncio.to_thread(_facts)
        if reg is None:
            try:
                reg = await register(url, conn.token, facts)
            except ServerRefused as exc:
                logger.info("desktop runners: %s refused this desktop: %s", sid, exc.code)
                self._status[sid] = (STATE_FAILED, str(exc.code))
                self._retry_at[sid] = loop.time() + RETRY_SECONDS
                return
            await asyncio.to_thread(keep_registration, sid, reg)
        agent = await asyncio.to_thread(_agent, sid, url, reg, facts, loop)
        task = asyncio.ensure_future(agent.run())
        self._running[sid] = _Running(task, agent, reg.runner_id)
        task.add_done_callback(lambda done, s=sid: self._ended(s, done))
        self._status[sid] = (STATE_READY, "")
        logger.info("desktop runners: running work for %s as %s", sid, reg.runner_id)

    def _ended(self, server_id: str, task: "asyncio.Task[int]") -> None:
        from kiro_crew.kirocrew_server.sandboxes.runner_agent import EXIT_REFUSED

        if task.cancelled():
            return
        running = self._running.get(server_id)
        if running is None or running.task is not task:
            return
        failed = task.exception()
        if failed is None and task.result() == EXIT_REFUSED:
            # The server does not know this desktop (removed, replaced, the
            # person disabled): register afresh, once the retry wait is over.
            self._stale.add(server_id)
            self._retry_at[server_id] = asyncio.get_running_loop().time() + RETRY_SECONDS
            self._status[server_id] = (STATE_FAILED, "refused")
        else:
            if failed is not None:
                logger.warning("desktop runners: %s agent ended: %r", server_id, failed)
            self._retry_at[server_id] = asyncio.get_running_loop().time() + RESTART_SECONDS
            self._status[server_id] = (STATE_FAILED, "stopped")
        self.kick()

    async def _stop(self, server_id: str) -> None:
        running = self._running.pop(server_id, None)
        if running is None:
            return
        # Now, not drained: a long poll in flight would hold a stop for its 25 s,
        # and the agent's own cleanup (its commands, its session hosts) runs on cancel.
        running.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await running.task

    async def _leave(self, row: dict[str, str]) -> None:
        """Remove this desktop on a server this computer is turned off for."""
        from kiro_crew.connected_servers import store

        sid = row["id"]
        try:
            reg = await asyncio.to_thread(registration, sid)
        except RegistrationUnreadable:
            # Off and on again is the way out of an entry that stays unreadable: the
            # server replaces this desktop's row when it registers under its name.
            await asyncio.to_thread(forget_registration, sid)
            return
        if reg is None:
            return
        conn = await asyncio.to_thread(store.connection, sid)
        if conn is not None:
            try:
                await unregister(row["url"], conn.token, reg.runner_id)
            except ServerRefused as exc:
                # Kept, so the next pass asks again; the server cannot place
                # anything here meanwhile, since no agent polls for it.
                logger.info("desktop runners: %s kept this desktop: %s", sid, exc.code)
                return
        await asyncio.to_thread(forget_registration, sid)

    async def leave_server(self, server_id: str, url: str, member_token: str) -> None:
        """A server is being disconnected: stop, remove the desktop there, forget it."""
        async with self._lock:
            await self._stop(server_id)
            self._status.pop(server_id, None)
            try:
                reg = await asyncio.to_thread(registration, server_id)
            except RegistrationUnreadable:
                reg = None
            if reg is not None and member_token:
                with contextlib.suppress(ServerRefused):
                    await unregister(url, member_token, reg.runner_id)
            await asyncio.to_thread(forget_registration, server_id)
            await asyncio.to_thread(forget_setting, server_id)


def _facts() -> dict[str, Any]:
    from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
        LEASES_ONLY_ENGINE,
        detect_facts,
    )

    return detect_facts(LEASES_ONLY_ENGINE)


def _agent(
    server_id: str,
    url: str,
    reg: Registration,
    facts: dict[str, Any],
    loop: asyncio.AbstractEventLoop,
) -> Any:
    """The pool runner agent for this desktop: process isolation, the token in the vault.

    A lease here runs as this computer's person, for that same person only, so
    the agent's rule against running a pool's leases as its own user (anyone the
    pool admits could read its token) does not apply: the pool admits no one else
    to this runner, and the token is in the vault, not a file. What it runs stays
    in this computer's sandbox, as the person's chats here do.
    """
    from kiro_crew.kirocrew_server.pools.runner_settings import ISOLATION_PROCESS
    from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
    from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE
    from kiro_crew.owner_only_files import mkdirs_owner_only

    folder = state_dir(server_id)
    mkdirs_owner_only(folder)

    def keep(runner_id: str, token: str) -> None:
        fresh = Registration(runner_id or reg.runner_id, token, reg.name)
        loop.run_in_executor(None, keep_registration, server_id, fresh)

    agent = RunnerAgent(
        server=url,
        token=reg.runner_token,
        name=reg.name or desktop_name(),
        labels=(),
        capacity=CAPACITY,
        state_dir=folder,
        engine=LEASES_ONLY_ENGINE,
        facts=facts,
        lease_isolations=(ISOLATION_PROCESS,),
        keep_token=keep,
        confine=True,
    )
    agent.runner_id = reg.runner_id
    agent.pooled = True
    return agent


__all__ = [
    "DesktopRunners",
    "Registration",
    "desktop_name",
    "is_on",
    "register",
    "set_on",
    "unregister",
]
