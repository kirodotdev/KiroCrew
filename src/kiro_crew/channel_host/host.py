"""Run each configured channel server and the events shims of its bots.

One process per server entry, started with the entry's ``env`` (``secret://``
references resolved from the vault) plus the host's own ``CHANNEL_*`` values.
The credential reaches that process's environment and nothing else: the host
clears its own copy once the child has started, a bot gets only a per-bot
action key, and the key file the bot's facade reads holds no credential.

Keys are minted when the host starts and kept across a respawn of the server,
so a bot's facade keeps working after the server restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, BinaryIO

from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.channel_host.settings import ServerSpec
from kiro_crew.channel_host.shim import CursorStore, EventsShim

logger = logging.getLogger(__name__)

#: What a ``Deliver`` returns for an event it took off the queue without delivering.
DROPPED = "dropped"

#: Environment a channel server inherits from the gateway; everything else is the entry's own.
_INHERITED_ENV = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
)
#: Extra environment the upload gate (``file_gate``) gets on top of the server's.
#: ``KIROCREW_WORKSPACE`` too: without it the gate judges against the default workspace
#: root, not this gateway's (a pod's is under its own home).
#: What the gate commands need to compose the same platform as this gateway: its data
#: home, workspace, code, and the inputs that pick its profile and policy ceiling.
_GATE_ENV = (
    "KIROCREW_HOME",
    "KIROCREW_WORKSPACE",
    "PYTHONPATH",
    "KIROCREW_PROFILE",
    "KIROCREW_PROJECT_DIR",
    "KIROCREW_OS_HOME",
    "KIROCREW_POD",
    "KIROCREW_EDITION_DIR",
)
#: Local policy files the operator pinned; a gate given none would boot the packaged
#: default ceiling instead. Paths, made absolute because the gate's cwd is not ours.
_GATE_POLICY_PATHS = ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY")


def _gate_env() -> dict[str, str]:
    """The env a gate command needs to boot this gateway's own policy ceiling.

    A centrally governed gateway hands its gates the cache-only markers, never the
    policy URL or its headers, the way a managed MCP child gets them.
    """
    from kiro_crew.agent import policy_cache_only_env

    env = {k: os.environ[k] for k in _GATE_ENV if k in os.environ}
    for key in _GATE_POLICY_PATHS:
        if os.environ.get(key):
            env[key] = os.path.abspath(os.path.expanduser(os.environ[key]))
    env.update(policy_cache_only_env())
    return env


START_WAIT_SECS = 30.0
STOP_GRACE_SECS = 5.0
RESPAWN_FIRST_SECS = 1.0
RESPAWN_CAP_SECS = 60.0
#: How often a running or held server's chat app is asked of the channels policy.
POLICY_RECHECK_SECS = 30.0

#: ``deliver(server, bot, session_key, event) -> taken``.
#: True when delivered, False to retry later, or :data:`DROPPED`.
Deliver = Callable[[str, str, str, dict[str, Any]], Awaitable["bool | str"]]


def runtime_file(state_root: Path, server: str, bot: str) -> Path:
    """The owner-only file one bot's facade reads: ``{url, key, channel_type, session}``.

    One file per bot, holding only that bot's key, so reading it hands a bot no
    other bot's grant.
    """
    return state_root / "keys" / server / f"{bot}.json"


def server_dir(state_root: Path, server: str) -> Path:
    """One server's own state directory (``CHANNEL_STATE_DIR``).

    Keys, cursors and server state sit in separate folders named by one plain name
    each, so no pair of names (``a.b`` and ``a`` + ``b``) can land on one path.
    """
    return state_root / "servers" / server


def cursor_file(state_root: Path, server: str) -> Path:
    return state_root / "cursors" / f"{server}.json"


def _free_loopback_port() -> int:
    # shortcut: the port is picked here and bound by the child, so another process
    # could take it in between. Another user's process then gets no key
    # (``_wait_listening`` reads whose server accepted its connection), but the start
    # fails; upgrade to a port file the server writes if that shows up.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _wait_listening(port: int, proc: asyncio.subprocess.Process, budget: float) -> bool:
    """Whether *proc*'s server listens on *port*, as this OS user, within *budget* seconds.

    A connect alone does not say whose server answered: the port is picked here and
    bound by the child, and it is kept across a respawn, so another process could
    hold it first. Keys go only to a server of the user the key files are restricted
    to, who can read them anyway. That owner is read from the server end of the
    connection made here, never from whatever listens on the port by then; a server
    of another user, or one whose owner cannot be read, is not this server.
    """
    from kiro_crew.platform_compat import loopback_peer_is_this_users

    loop = asyncio.get_running_loop()
    end = loop.time() + budget
    owner: bool | None = True
    while loop.time() < end and proc.returncode is None:
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.2)
            continue
        try:
            owner = await asyncio.to_thread(
                loopback_peer_is_this_users,
                writer.get_extra_info("sockname"),
                writer.get_extra_info("peername"),
            )
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        if owner:
            return True
        await asyncio.sleep(0.2)
    if not owner:
        logger.warning(
            "channel host: the server on port %d is %s",
            port,
            "another user's" if owner is False else "of a user this host could not read",
        )
    return False


class ServerProcess:
    def __init__(
        self,
        spec: ServerSpec,
        state_root: Path,
        resolve_env: Callable[[dict[str, str]], dict[str, str]],
        permitted: Callable[[str], Awaitable[bool]] | None = None,
        bot_permitted: Callable[[str, str], Awaitable[bool]] | None = None,
    ):
        self.spec = spec
        #: The channels policy, asked with the entry's ``channel_type``.
        self.permitted = permitted
        #: Whether one bot session may post through this chat app now.
        self.bot_permitted = bot_permitted
        self.state_root = state_root
        self.resolve_env = resolve_env
        self.action_keys = {b.name: secrets.token_urlsafe(32) for b in spec.bots}
        self.event_keys = {b.name: secrets.token_urlsafe(32) for b in spec.bots}
        self.port = 0
        #: Set once a key file named this port: from then on facades hold the URL,
        #: so the port is kept across every respawn, failed ones included.
        self.published = False
        self.proc: asyncio.subprocess.Process | None = None
        self.ready = asyncio.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def url_now(self) -> str:
        """:attr:`url` as a callable: the port changes on each respawn."""
        return self.url

    def _child_env(self) -> dict[str, str]:
        # Function-local: the bot facade imports this module and needs no config.
        from kiro_crew.config.loader import _session_work_dir

        env = {k: os.environ[k] for k in _INHERITED_ENV if k in os.environ}
        env.update(self.resolve_env(self.spec.env))
        gate_env = _gate_env()
        env.update(
            {
                "CHANNEL_PORT": str(self.port),
                # The server exits once this process is gone, so a gateway killed
                # without its children leaves no server holding the state lock.
                "CHANNEL_HOST_PID": str(os.getpid()),
                "CHANNEL_ACCOUNT": self.spec.account,
                # The ``channels`` member every gate above asks for this entry; a
                # server that speaks a fixed chat app refuses a member not its own.
                "CHANNEL_TYPE": self.spec.policy_member,
                "CHANNEL_STATE_DIR": str(server_dir(self.state_root, self.spec.name)),
                "CHANNEL_ACTION_KEYS": json.dumps({k: b for b, k in self.action_keys.items()}),
                "CHANNEL_EVENT_KEYS": json.dumps({k: b for b, k in self.event_keys.items()}),
                "CHANNEL_ALLOW_SENDERS": json.dumps(
                    {b.name: list(b.allow_senders) for b in self.spec.bots}
                ),
                "CHANNEL_WORK_DIRS": json.dumps(
                    {b.name: str(_session_work_dir(b.session)) for b in self.spec.bots}
                ),
                "CHANNEL_FILE_GATE": json.dumps(
                    {
                        "argv": [
                            sys.executable,
                            "-P",
                            "-m",
                            "kiro_crew.channel_host",
                            "gate-file",
                            "--server",
                            self.spec.name,
                        ],
                        # The gate must find this gateway's data home and code.
                        "env": gate_env,
                    }
                ),
                # The policy's account ceiling for this chat app, asked once the
                # server knows which account its token signed in to.
                "CHANNEL_POSTURE_GATE": json.dumps(
                    {
                        "argv": [
                            sys.executable,
                            "-P",
                            "-m",
                            "kiro_crew.channel_host",
                            "posture",
                            "--member",
                            self.spec.policy_member,
                        ],
                        "env": gate_env,
                    }
                ),
            }
        )
        return env

    def _open_log(self) -> BinaryIO:
        folder = server_dir(self.state_root, self.spec.name)
        folder.mkdir(parents=True, exist_ok=True)
        # Not followed through a link: the server runs outside the agents' sandbox,
        # and an agent can plant one at this path in the data home.
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        return os.fdopen(os.open(folder / "server.log", flags, 0o600), "ab")

    def _drop_key_files(self) -> None:
        for b in self.spec.bots:
            runtime_file(self.state_root, self.spec.name, b.name).unlink(missing_ok=True)

    async def _start(self) -> asyncio.subprocess.Process:
        from kiro_crew.platform_compat import IS_POSIX

        # The port is kept across a respawn: a bot facade holds the URL it read once,
        # so a new port would strand it. A fresh one is picked only after a start
        # that never listened, in case something else took the old one.
        if not self.port:
            self.port = _free_loopback_port()
        env = await asyncio.to_thread(self._child_env)
        log = await asyncio.to_thread(self._open_log)
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.spec.command,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=IS_POSIX,
            )
        except BaseException:
            await asyncio.shield(asyncio.to_thread(log.close))
            raise
        finally:
            env.clear()  # the resolved credential stays in the child only
        try:
            # Inside the reap guard: a stop during this close still reaps the child.
            await asyncio.to_thread(log.close)
            listening = await _wait_listening(self.port, proc, START_WAIT_SECS)
        except BaseException:
            # A stop that lands while the server is still starting: ``run`` has no
            # handle on this child yet, so it is reaped here or never.
            await asyncio.shield(self._reap(proc))
            raise
        if not listening:
            logger.warning("channel host: server %r did not start listening", self.spec.name)
            if not self.published:
                self.port = 0  # nobody holds this URL yet, so a fresh port is safe
            await self._reap(proc)
            raise OSError("channel server did not start")
        try:
            for b in self.spec.bots:
                await asyncio.to_thread(
                    runtime_file(self.state_root, self.spec.name, b.name).parent.mkdir,
                    parents=True,
                    exist_ok=True,
                )
                await asyncio.to_thread(
                    atomic_write,
                    runtime_file(self.state_root, self.spec.name, b.name),
                    json.dumps(
                        {
                            "url": self.url,
                            "key": self.action_keys[b.name],
                            # The facade asks the policy for this member and this
                            # bot's own session, the identity outbound gates judge.
                            "channel_type": self.spec.policy_member,
                            "session": b.session,
                        }
                    ),
                    restrict_to_owner=True,
                )
        except BaseException:
            # Not published, so ``run`` never holds this child: reap it here, and
            # leave no key file naming it.
            # Reaped first: a key file that cannot be removed must not leave the
            # child running with the state-directory lock.
            try:
                await asyncio.shield(self._reap(proc))
            finally:
                await asyncio.shield(asyncio.to_thread(self._drop_key_files))
            raise
        self.published = True
        return proc

    async def _reap(self, proc: asyncio.subprocess.Process) -> None:
        from kiro_crew.platform_compat import terminate_and_reap

        if proc.returncode is None:
            await terminate_and_reap(proc, grace=STOP_GRACE_SECS)

    async def _push_posting(self) -> None:
        """Tell the server which of its bots the policy lets post now.

        Asked per bot, for its own session: its ``capabilities.messaging`` grant and
        its ``channels`` member. The server refuses a bot's tool calls until told
        yes, so a bot that calls it without the facade is held to the same answer.
        """
        for b in self.spec.bots:
            allowed = self.bot_permitted is None or await self.bot_permitted(
                b.session, self.spec.policy_member
            )
            try:
                async with McpHttpClient(self.url, self.event_keys[b.name]) as client:
                    await client.call_tool("set_posting", {"allowed": allowed}, timeout=30)
            except (ChannelServerError, OSError) as exc:
                logger.warning(
                    "channel host: %s/%s posting not set (%s)", self.spec.name, b.name, exc
                )

    async def _wait_or_denied(self, proc: asyncio.subprocess.Process) -> int | None:
        """Wait for *proc* to exit; stop it first if the policy denies its app meanwhile.

        The gateway enforces the deny on the server process itself, so a bot that
        reaches the server without its facade cannot post past it either.
        """
        while True:
            await self._push_posting()
            try:
                return await asyncio.wait_for(proc.wait(), POLICY_RECHECK_SECS)
            except TimeoutError:
                pass
            if self.permitted is not None and not await self.permitted(self.spec.policy_member):
                logger.warning(
                    "channel host: server %r is now denied by the channels policy; stopping",
                    self.spec.name,
                )
                await self._reap(proc)
                return proc.returncode

    async def run(self) -> None:
        delay = RESPAWN_FIRST_SECS
        try:
            while True:
                if self.permitted is not None and not await self.permitted(self.spec.policy_member):
                    logger.warning(
                        "channel host: server %r is denied by the channels policy; not started",
                        self.spec.name,
                    )
                    await asyncio.sleep(POLICY_RECHECK_SECS)
                    continue
                # Any failure of one server is logged and retried with back-off: an
                # exception out of here would cancel every other server and shim in
                # the host's TaskGroup. A cancel (a BaseException) still stops it.
                try:
                    self.proc = await self._start()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "channel host: server %r failed to start: %r", self.spec.name, exc
                    )
                else:
                    self.ready.set()
                    delay = RESPAWN_FIRST_SECS
                    try:
                        code: int | str | None = await self._wait_or_denied(self.proc)
                    except Exception as exc:  # noqa: BLE001
                        code = repr(exc)
                        await asyncio.shield(self._reap(self.proc))  # no second writer
                    self.ready.clear()
                    logger.warning(
                        "channel host: server %r exited (%s); restarting", self.spec.name, code
                    )
                await asyncio.sleep(delay)
                delay = min(delay * 2, RESPAWN_CAP_SECS)
        finally:
            self.ready.clear()
            try:
                if self.proc is not None:
                    await asyncio.shield(self._reap(self.proc))
            finally:
                await asyncio.shield(asyncio.to_thread(self._drop_key_files))


class ChannelHost:
    def __init__(
        self,
        specs: list[ServerSpec],
        state_root: Path,
        deliver: Deliver,
        resolve_env: Callable[[dict[str, str]], dict[str, str]],
        permitted: Callable[[str], Awaitable[bool]] | None = None,
        bot_permitted: Callable[[str, str], Awaitable[bool]] | None = None,
        stop: Callable[[str, str, str], Awaitable[None]] | None = None,
    ):
        self.state_root = state_root
        self.deliver = deliver
        self._cursor_stores: dict[str, CursorStore] = {}
        #: Cancels the turn running in a session, for a chat app's Stop press.
        self.stop = stop
        self.servers = [
            ServerProcess(s, state_root, resolve_env, permitted, bot_permitted) for s in specs
        ]

    def _shim(self, server: ServerProcess, bot: str, session_key: str) -> EventsShim:
        async def take(event: dict[str, Any]) -> bool:
            if not server.ready.is_set():
                return False
            if event["data"].get("kind") == "stop" and self.stop is not None:
                # A person pressed Stop: the running turn is cancelled now, not
                # handed a "(stop)" message once it has finished.
                try:
                    await self.stop(
                        server.spec.name,
                        session_key,
                        str(event["data"].get("conversation_id") or ""),
                    )
                except Exception:  # noqa: BLE001 - the Stop stays unacked and is tried again
                    logger.exception("channel host: stop in %r failed", session_key)
                    return False
                return True
            try:
                taken = await self.deliver(server.spec.name, bot, session_key, event)
            except Exception:  # noqa: BLE001 - the event stays unacked and is tried again
                logger.exception("channel host: delivery to %r failed", session_key)
                return False
            # DROPPED: taken off the queue but never delivered (a conversation the
            # policy refuses).
            return taken is DROPPED or bool(taken)

        return EventsShim(
            server.spec.name,
            bot,
            lambda: server.url,
            server.event_keys[bot],
            self._cursor_store(server.spec.name),
            take,
        )

    def _cursor_store(self, server: str) -> CursorStore:
        """One store per server file, shared by its bots' shims, so its lock holds."""
        store = self._cursor_stores.get(server)
        if store is None:
            store = self._cursor_stores[server] = CursorStore(cursor_file(self.state_root, server))
        return store

    async def _shim_when_ready(self, server: ServerProcess, shim: EventsShim) -> None:
        await server.ready.wait()
        await shim.run()

    async def run(self) -> None:
        await asyncio.to_thread(self.state_root.mkdir, parents=True, exist_ok=True)
        async with asyncio.TaskGroup() as tg:
            for server in self.servers:
                tg.create_task(server.run(), name=f"channel-server-{server.spec.name}")
                for bot in server.spec.bots:
                    shim = self._shim(server, bot.name, bot.session)
                    tg.create_task(
                        self._shim_when_ready(server, shim),
                        name=f"channel-shim-{server.spec.name}-{bot.name}",
                    )
