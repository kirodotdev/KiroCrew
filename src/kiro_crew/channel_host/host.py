"""Run each configured channel server and the events shims of its bots.

One process per server entry, started with the entry's ``env`` (``secret://``
references resolved from the vault) plus the host's own ``CHANNEL_*`` values.
The credential reaches that process's environment and nothing else: the host
clears its own copy once the child has started, a bot gets only a per-bot
action key, and the key file the bot's facade reads holds no credential.

Keys are minted when the host starts and kept across a respawn of the server,
so a bot's facade keeps working after the server restarts. A UI key is minted
too (``CHANNEL_UI_KEYS``), held by this process alone: the Crew API's routes
call a server's UI tools with it (:meth:`ChannelHost.ui_call`).

A server named in *routed* routes each event to a session of the bot
(:mod:`kiro_crew.channel_host.routing`) instead of the bot's one ``session``.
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
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, BinaryIO

from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.channel_host.routing import Delivery, Routes
from kiro_crew.channel_host.settings import BotSpec, ServerSpec
from kiro_crew.channel_host.shim import DROPPED, SECRET_BYTES, CursorStore, EventsShim, Joined
from kiro_crew.http_proxy import _PROXY_ENV_VARS
from kiro_crew.owner_only_files import ensure_directory

logger = logging.getLogger(__name__)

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
#: Chat apps whose server reaches its platform through the gateway's own proxy
#: setting: the WeCom server runs the built-in WeCom client, which reads it.
_PROXY_MEMBERS = frozenset({"wecom"})
#: The gateway's own proxy variables, and the hosts that bypass them.
_PROXY_ENV = (*_PROXY_ENV_VARS, "NO_PROXY", "no_proxy")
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
#: How long a server's replacement waits for a shim to finish the page it delivers.
TAKING_WAIT_SECS = 10.0
#: The longest a bot's removal waits to tell the server no, a posting push in flight for
#: the bot included: the client's three requests at 30 seconds each. Past it the restart
#: alone takes the bot's keys away.
REVOKE_WAIT_SECS = 90.0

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


def queue_file(state_root: Path, server: str) -> Path:
    """A routed server's per-session queues (:class:`routing.Delivery`)."""
    return state_root / "queues" / f"{server}.json"


def _free_loopback_port() -> int:
    # shortcut: the port is picked here and bound by the child, so another process
    # could take it in between. Another user's process then gets no key
    # (``_wait_listening`` reads whose server accepted its connection), but the start
    # fails; upgrade to a port file the server writes if that shows up.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


#: The server's environment name for the descriptor it hands its secret over.
PROOF_FD_ENV = "CHANNEL_PROOF_FD"
#: Whether a server here can keep a secret from another process of its own user:
#: Linux, where it can close its memory and descriptors to them (non-dumpable).
#: shortcut: Linux only; elsewhere no server is asked for a secret, so no message
#: is the owner's. Add a platform once a server there can prove the same.
_HANDS_SECRET = sys.platform == "linux"


def proves_live() -> bool:
    """Whether this host can ask a channel server to prove a message live."""
    return _HANDS_SECRET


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
        host_env: dict[str, str] | None = None,
        builtin: bool = False,
        bot_id_holder: Callable[[str, str], str] | None = None,
    ):
        self.spec = spec
        #: Kiro bot messaging's own server: no ``channels`` rule, its posture's
        #: conversation list included, governs it, so its gate is told so.
        self.builtin = builtin
        #: ``(this server, WeCom Bot ID)`` -> another server that started on that id,
        #: or ``""`` (``ChannelHost.bot_id_holder``).
        self.bot_id_holder = bot_id_holder
        #: The WeCom Bot ID this server's running child was started on, as resolved
        #: then: it is this server's until that child is gone (or never launched),
        #: whatever its reference reads now. ``""`` while no child runs.
        self.signed_in_as = ""
        #: ``CHANNEL_*`` values the gateway sets for this server beside the host's own
        #: (the relay door's address and key, ``channel_host.slack_relay``).
        self.host_env = dict(host_env or {})
        #: The channels policy, asked with the entry's ``channel_type``.
        self.permitted = permitted
        #: Whether one bot session may post through this chat app now.
        self.bot_permitted = bot_permitted
        self.state_root = state_root
        self.resolve_env = resolve_env
        self.action_keys = {b.name: secrets.token_urlsafe(32) for b in spec.bots}
        self.event_keys = {b.name: secrets.token_urlsafe(32) for b in spec.bots}
        self.ui_key = secrets.token_urlsafe(32)
        self.port = 0
        #: Set once a key file named this port: from then on facades hold the URL,
        #: so the port is kept across every respawn, failed ones included.
        self.published = False
        self.proc: asyncio.subprocess.Process | None = None
        self.ready = asyncio.Event()
        #: Counts this server's starts and stops: a poll answer is believed only
        #: while the number it was asked under still stands (``EventsShim._stream``).
        self.start = 0
        #: The secret the running start's server made and handed over
        #: (:meth:`_take_secret`), empty for none. Under it the server vouches for
        #: its poll answers.
        self.secret = b""
        self._secret_task: asyncio.Task[None] | None = None
        #: Why the last start failed, for the status route; None once it runs.
        self.last_error: str | None = None
        #: Counts the starts that reached listening, so a caller can wait for the next.
        self.starts = 0
        #: Per bot, the start number whose process took its ``set_posting``: until
        #: the running one has (``posted_now``), the bot's tools are refused there.
        self.posted: dict[str, int] = {}
        #: Per bot, held while a ``set_posting`` for it is sent, so they land in order.
        #: Goes with the bot's keys (:meth:`remove_bot`).
        self._posting: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        #: Bumped by :meth:`add_bot`; a child started from an older count lacks a
        #: Bot's keys and is restarted before anyone is told it is ready.
        self.keys_version = 0
        self._started_keys = 0
        #: Set by :meth:`replace`: a wait before the next start ends now.
        self._wake = asyncio.Event()
        #: The restart's stop-and-reap task, kept until done, and bots whose key
        #: retirement is not yet confirmed (name -> their old event key).
        self._restart_reap: asyncio.Task[None] | None = None
        self._restart_reap_proc: asyncio.subprocess.Process | None = None
        self._pending_retirements: dict[str, str] = {}

    def _schedule_restart_reap(self, proc: asyncio.subprocess.Process) -> asyncio.Task[None]:
        """Stop *proc*'s whole tree for a restart, once per running process."""
        task = self._restart_reap
        if task is not None and not task.done() and self._restart_reap_proc is proc:
            return task
        task = asyncio.create_task(self._reap_for_restart(proc))
        self._restart_reap = task
        self._restart_reap_proc = proc
        return task

    def add_bot(self, bot: BotSpec) -> None:
        """Mint *bot*'s keys and restart the server so it knows them."""
        self.spec = replace(self.spec, bots=(*self.spec.bots, bot))
        self.action_keys[bot.name] = secrets.token_urlsafe(32)
        self.event_keys[bot.name] = secrets.token_urlsafe(32)
        self.keys_version += 1
        if self.proc is not None:
            # run() respawns it on the same port with the new keys. Not ready
            # from here, so no call reaches the process that is going away. A
            # launcher that already exited still needs its retained tree Job ended.
            self.ready.clear()
            self._schedule_restart_reap(self.proc)

    async def _revoke_posting(self, name: str, event_key: str, posting: asyncio.Lock) -> bool:
        """Ask the running server to refuse all posting by *name*; True once it says no."""
        try:
            async with asyncio.timeout(REVOKE_WAIT_SECS), posting:
                async with McpHttpClient(self.url, event_key) as client:
                    await client.call_tool("set_posting", {"allowed": False}, timeout=30)
        except (ChannelServerError, OSError) as exc:  # a TimeoutError is an OSError
            logger.warning(
                "channel host: %s/%s posting not revoked (%r)", self.spec.name, name, exc
            )
            return False
        return True

    async def remove_bot(self, name: str) -> None:
        """Take *name*'s keys away: tell the running server it may not post, drop its
        keys and key file, and restart the server without them."""
        event_key = self.event_keys.get(name)
        retry = event_key is None
        if event_key is None:
            event_key = self._pending_retirements.get(name)
            if event_key is None:
                return
        else:
            # Dropped first, so no new posting push (``_push_posting``) for it starts; the no
            # below waits for one in flight, on the lock that one holds.
            self.event_keys.pop(name, None)
            self.action_keys.pop(name, None)
            self.posted.pop(name, None)
            posting = self._posting.pop(name, asyncio.Lock())
            self.spec = replace(self.spec, bots=tuple(b for b in self.spec.bots if b.name != name))
            self._pending_retirements[name] = event_key
        if retry:
            posting = asyncio.Lock()
        revoked = False
        if self.ready.is_set():
            # Best-effort: the restart below drops the key in any case, and until
            # then the server refuses the Bot's model tools.
            revoked = await self._revoke_posting(name, event_key, posting)
        if not retry:
            try:
                await asyncio.to_thread(
                    runtime_file(self.state_root, self.spec.name, name).unlink, missing_ok=True
                )
            except OSError as exc:
                # The restart below still retires the server that knows the keys; a
                # key file left behind names a key no server accepts any more.
                logger.warning(
                    "channel host: %s/%s key file not removed (%s)", self.spec.name, name, exc
                )
            self.keys_version += 1
        reap = self._restart_reap
        if retry and reap is not None and reap.done():
            reap = None
        if reap is None and self.proc is not None:
            reap = self._schedule_restart_reap(self.proc)
        stopped = True
        if reap is not None:
            self.ready.clear()
            try:
                await asyncio.shield(reap)
            except OSError as exc:
                stopped = False
                failure = f"channel server tree stop failed: {exc}"
                self.last_error = failure
                logger.warning("channel host: server %r %s", self.spec.name, failure)
                if not revoked:
                    raise OSError(
                        f"channel host: {self.spec.name}/{name} retirement is pending: {failure}"
                    ) from exc
        if revoked or stopped:
            self._pending_retirements.pop(name, None)

    async def replace(self, spec: ServerSpec) -> None:
        """Run *spec* from the next start, which is asked for now.

        The port stays, and a bot both specs give to the same Bot and session keeps
        its keys, so a facade open on this server keeps working. Any other bot of
        the old spec loses its keys as :meth:`remove_bot` takes them (one whose name
        now goes to another Bot too: the first Bot's open facade holds the old key),
        and each new one gets keys of its own. The key files go until the next start
        listens, so the Bots page never reads a server that is down as connected.
        """
        was = {b.name: (b.crew_bot, b.session) for b in self.spec.bots}
        kept = {b.name for b in spec.bots if was.get(b.name) == (b.crew_bot, b.session)}
        for gone in [name for name in self.event_keys if name not in kept]:
            await self.remove_bot(gone)
        try:
            await asyncio.to_thread(self._drop_key_files)
        except OSError as exc:
            logger.warning("channel host: %s key files not removed (%s)", self.spec.name, exc)
        self.spec = spec
        for b in spec.bots:
            self.action_keys.setdefault(b.name, secrets.token_urlsafe(32))
            self.event_keys.setdefault(b.name, secrets.token_urlsafe(32))
        self.keys_version += 1
        self.last_error = None
        # A start that failed, or one the policy holds, is tried again now.
        self._wake.set()
        reap = self._restart_reap
        if reap is None and self.proc is not None:
            # Route both restart paths through the recorded reap, whose failure
            # run() checks before spawning the replacement.
            reap = self._schedule_restart_reap(self.proc)
        if reap is not None:
            self.ready.clear()
            try:
                await asyncio.shield(reap)
            except OSError as exc:
                self._log_tree_stop_failure(exc)

    async def _pause(self, secs: float) -> None:
        """Wait *secs* before the next start, or less once :meth:`replace` asks for one."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), secs)
        self._wake.clear()

    async def listening(self, after: int, timeout: float) -> bool:
        """Whether a start later than start number *after* listens within *timeout*
        seconds. False as soon as a start fails: its retries are not waited out."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not (self.starts > after and self.ready.is_set()):
            if self.last_error is not None or loop.time() > end:
                return False
            await asyncio.sleep(0.1)
        return True

    async def restarted(self, after: int, timeout: float = START_WAIT_SECS * 2) -> bool:
        """Wait until a start later than start number *after* is listening."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not (self.starts > after and self.ready.is_set()):
            if loop.time() > end:
                return False
            await asyncio.sleep(0.1)
        return True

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
        if self.spec.policy_member in _PROXY_MEMBERS:
            env.update({k: os.environ[k] for k in _PROXY_ENV if k in os.environ})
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
                "CHANNEL_UI_KEYS": json.dumps({self.ui_key: "crew-api"}),
                "CHANNEL_ALLOW_SENDERS": json.dumps(
                    {b.name: list(b.allow_senders) for b in self.spec.bots}
                ),
                "CHANNEL_WORK_DIRS": json.dumps(
                    # A routed bot (bot messaging) has no one session, so no work dir.
                    {b.name: str(_session_work_dir(b.session)) for b in self.spec.bots if b.session}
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
                            *(["--builtin"] if self.builtin else []),
                        ],
                        "env": gate_env,
                    }
                ),
            }
        )
        if self.spec.shared:
            env["CHANNEL_CONVERSATIONS"] = json.dumps(
                {b.name: list(b.allow_conversations) for b in self.spec.bots}
            )
        env.update(self.host_env)
        return env

    def _open_log(self) -> BinaryIO:
        folder = server_dir(self.state_root, self.spec.name)
        ensure_directory(folder)
        # Not followed through a link: the server runs outside the agents' sandbox,
        # and an agent can plant one at this path in the data home.
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        return os.fdopen(os.open(folder / "server.log", flags, 0o600), "ab")

    def _drop_key_files(self) -> None:
        for b in self.spec.bots:
            runtime_file(self.state_root, self.spec.name, b.name).unlink(missing_ok=True)

    async def _assign_tree_job(self, proc: asyncio.subprocess.Process) -> None:
        """Put *proc* in its Windows tree Job off the loop, finishing before cleanup."""
        from kiro_crew.executors import subprocess_executor
        from kiro_crew.platform_compat import start_in_tree_job

        loop = asyncio.get_running_loop()
        job = loop.run_in_executor(subprocess_executor(), start_in_tree_job, proc)
        try:
            await asyncio.shield(job)
        except asyncio.CancelledError:
            # The suspended child still belongs to this start: let the Job
            # assignment and resume finish before the cleanup guard reaps it.
            while not job.done():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(job)
            raise

    async def _start(self) -> asyncio.subprocess.Process:
        from kiro_crew.platform_compat import CREATE_SUSPENDED, IS_POSIX, IS_WINDOWS

        # First: a failure from here on, a port that cannot be had included, is this
        # start's own, so ``run`` records it and backs off.
        self._started_keys = self.keys_version
        # The port is kept across a respawn: a bot facade holds the URL it read once,
        # so a new port would strand it. A fresh one is picked only after a start
        # that never listened, in case something else took the old one.
        if not self.port:
            self.port = _free_loopback_port()
        env = await asyncio.to_thread(self._child_env)
        if self.spec.policy_member == "wecom":
            bot_id = env.get("WECOM_BOT_ID", "")
            holder = self.bot_id_holder(self.spec.name, bot_id) if self.bot_id_holder else ""
            if bot_id and holder:
                # WeCom keeps one connection per bot: this start would sign the other out.
                env.clear()
                raise OSError(f"{holder} runs on the same WeCom Bot ID")
            self.signed_in_as = bot_id
        log = await asyncio.to_thread(self._open_log)
        if self._started_keys != self.keys_version:
            # Replaced during the two waits above: nothing is spawned from a mix of
            # two specs, or on the policy's yes to the old one. ``run`` asks again.
            env.clear()
            await asyncio.to_thread(log.close)
            raise OSError("the server's settings changed before it was spawned")
        self._retire()
        start = self.start
        # One socket pair per start, never a path, a pipe or the environment: a
        # sandboxed chat shares the process table and the data home, and can open
        # another process's pipes and files through ``/proc`` but not its sockets.
        # The server writes its secret to its end; only this process holds the other.
        mine, theirs = socket.socketpair() if _HANDS_SECRET else (None, None)
        if theirs is not None:
            env[PROOF_FD_ENV] = str(theirs.fileno())
        spawn_kwargs: dict[str, Any] = {}
        if IS_WINDOWS:
            spawn_kwargs["creationflags"] = CREATE_SUSPENDED
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.spec.command,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=IS_POSIX,
                pass_fds=() if theirs is None else (theirs.fileno(),),
                **spawn_kwargs,
            )
        except BaseException:
            if mine is not None:
                mine.close()
            await asyncio.shield(asyncio.to_thread(log.close))
            raise
        finally:
            if theirs is not None:
                theirs.close()  # the server holds its own copy
            env.clear()  # the resolved credential stays in the child only
        if mine is not None:
            self._secret_task = asyncio.create_task(self._take_secret(mine, proc, start))
        try:
            if IS_WINDOWS and isinstance(proc, asyncio.subprocess.Process):
                await self._assign_tree_job(proc)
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
                    ensure_directory, runtime_file(self.state_root, self.spec.name, b.name).parent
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

    def _retire(self) -> None:
        """End the current start: its secret is dropped and its number moves on.

        Called before each start and when a server is stopped or seen gone, so an
        answer asked for under an earlier start is believed no more.
        """
        self.start += 1
        self.secret = b""
        if self._secret_task is not None:
            self._secret_task.cancel()
            self._secret_task = None

    async def _take_secret(
        self, sock: socket.socket, proc: asyncio.subprocess.Process, start: int
    ) -> None:
        """Read the secret the server of start *start* made, from this start's socket pair.

        The server writes it only once it has closed its memory and descriptors to
        other processes of its user, then closes its end. Exactly
        ``SECRET_BYTES`` bytes and then the end of the stream count: a short read,
        a longer one, or none within the start wait leaves this start without a
        secret, as does a start that another has replaced by then.
        """
        loop = asyncio.get_running_loop()
        got = b""
        try:
            sock.setblocking(False)
            async with asyncio.timeout(START_WAIT_SECS):
                while len(got) <= SECRET_BYTES:
                    chunk = await loop.sock_recv(sock, SECRET_BYTES + 1 - len(got))
                    if not chunk:
                        break
                    got += chunk
        except (OSError, TimeoutError):
            return
        finally:
            sock.close()
        if len(got) == SECRET_BYTES and self.start == start and proc.returncode is None:
            self.secret = got

    async def _end_retained_tree_job(self, proc: asyncio.subprocess.Process) -> bool:
        """End *proc*'s retained Windows tree Job, if it has one. True when ended."""
        from kiro_crew.platform_compat import IS_WINDOWS, end_tree_job

        pid = getattr(proc, "pid", None)
        if not IS_WINDOWS or type(pid) is not int or pid <= 1:
            return False
        return bool(await asyncio.to_thread(end_tree_job, pid))

    async def _reap(self, proc: asyncio.subprocess.Process) -> bool:
        from kiro_crew.platform_compat import IS_WINDOWS, terminate_and_reap

        self._retire()
        if proc.returncode is None:
            await terminate_and_reap(proc, grace=STOP_GRACE_SECS)
        if IS_WINDOWS:
            # Launcher exit alone does not prove the Windows tree stopped; only
            # ending its retained tree Job does.
            return await self._end_retained_tree_job(proc)
        return True

    async def _reap_for_restart(self, proc: asyncio.subprocess.Process) -> None:
        confirmed = await self._reap(proc)
        if confirmed is False:
            raise OSError(f"channel server tree stop was not confirmed for pid {proc.pid}")

    def _log_tree_stop_failure(self, exc: Exception) -> None:
        failure = f"channel server tree stop failed: {exc}"
        self.last_error = failure
        logger.warning("channel host: server %r %s", self.spec.name, failure)

    async def _push_posting(self) -> None:
        """Tell the server which of its bots the policy lets post now.

        Asked per bot, for its own session: its ``capabilities.messaging`` grant and
        its ``channels`` member (Kiro bot messaging asks neither, only that the bot
        has a session: ``bot_messaging_boot.bot_posts_permitted``). The server refuses a bot's tool calls until told
        yes, so a bot that calls it without the facade is held to the same answer.
        A bot's answer is sent under its own lock and only for the key it was asked
        for, so none is sent once :meth:`remove_bot` says no. One this gave up on (a
        timeout) may still land after that no; the restart that follows ends it.
        """
        start = self.starts
        for b in self.spec.bots:
            key = self.event_keys.get(b.name)
            if key is None:
                continue  # removed meanwhile
            allowed = self.bot_permitted is None or await self.bot_permitted(
                b.session, self.spec.policy_member
            )
            if self.event_keys.get(b.name) != key:
                continue  # removed meanwhile, or made again: this answer was for the old key
            try:
                async with self._posting[b.name]:
                    if self.event_keys.get(b.name) != key:
                        continue  # removed while this waited: its last word was no
                    async with McpHttpClient(self.url, key) as client:
                        await client.call_tool("set_posting", {"allowed": allowed}, timeout=30)
                    if self.event_keys.get(b.name) == key:
                        self.posted[b.name] = start
            except (ChannelServerError, OSError) as exc:
                logger.warning(
                    "channel host: %s/%s posting not set (%s)", self.spec.name, b.name, exc
                )

    def posted_now(self, bot: str) -> bool:
        """Whether the running process has taken *bot*'s posting decision."""
        return self.ready.is_set() and self.posted.get(bot) == self.starts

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
                pending = self._restart_reap
                if pending is not None:
                    try:
                        await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self._restart_reap = None
                        self._restart_reap_proc = None
                        self._log_tree_stop_failure(exc)
                        # One backoff, then retry the start: an unconfirmed stop
                        # never keeps the channel down until the host restarts.
                        await self._pause(RESPAWN_CAP_SECS)
                        continue
                    self._restart_reap = None
                    self._restart_reap_proc = None
                asked = self.keys_version
                if self.permitted is not None and not await self.permitted(self.spec.policy_member):
                    logger.warning(
                        "channel host: server %r is denied by the channels policy; not started",
                        self.spec.name,
                    )
                    await self._pause(POLICY_RECHECK_SECS)
                    continue
                if asked != self.keys_version:
                    # Replaced while the policy was asked: its yes was for the spec
                    # before, so it is asked again for the one that would start.
                    continue
                # Any failure of one server is logged and retried with back-off: an
                # exception out of here would cancel every other server and shim in
                # the host's TaskGroup. A cancel (a BaseException) still stops it.
                try:
                    self.proc = await self._start()
                except Exception as exc:  # noqa: BLE001
                    # No child runs on the id this start resolved.
                    self.signed_in_as = ""
                    logger.warning(
                        "channel host: server %r failed to start: %r", self.spec.name, exc
                    )
                    if self._started_keys == self.keys_version:
                        self.last_error = f"the server did not start: {exc}"
                    else:
                        # Launched on settings :meth:`replace` has since changed: its
                        # failure is not the new launch's, which runs at once.
                        delay = 0.0
                else:
                    if self._started_keys != self.keys_version:
                        # A Bot was added, or the settings replaced, while this child
                        # started, after its keys were read: the wait below ends at
                        # once and it respawns. Its key files go with it, so a next
                        # start that never listens does not read as connected.
                        self.ready.clear()
                        try:
                            await asyncio.shield(self._schedule_restart_reap(self.proc))
                        except OSError as exc:
                            self._log_tree_stop_failure(exc)
                        self.signed_in_as = ""
                        try:
                            await asyncio.to_thread(self._drop_key_files)
                        except OSError as exc:
                            logger.warning(
                                "channel host: %s key files not removed (%s)", self.spec.name, exc
                            )
                        delay = 0.0
                    else:
                        self.starts += 1
                        self.ready.set()
                        self.last_error = None
                        delay = RESPAWN_FIRST_SECS
                    try:
                        code: int | str | None = await self._wait_or_denied(self.proc)
                    except Exception as exc:  # noqa: BLE001
                        code = repr(exc)
                        await asyncio.shield(self._reap(self.proc))  # no second writer
                    self.ready.clear()
                    self._retire()
                    # Its child is gone: the id is free until the next start resolves it.
                    self.signed_in_as = ""
                    logger.warning(
                        "channel host: server %r exited (%s); restarting", self.spec.name, code
                    )
                await self._pause(delay)
                # The at-once respawn after a key change is one pass only: from
                # there a failing start backs off again from the first wait.
                delay = min(max(delay * 2, RESPAWN_FIRST_SECS), RESPAWN_CAP_SECS)
        finally:
            self.ready.clear()
            pending = self._restart_reap
            self._restart_reap = None
            self._restart_reap_proc = None
            if pending is not None:
                if pending.done():
                    with contextlib.suppress(BaseException):
                        pending.exception()
                else:
                    with contextlib.suppress(Exception):
                        await asyncio.shield(pending)
            try:
                if self.proc is not None:
                    await asyncio.shield(self._reap(self.proc))
                self.signed_in_as = ""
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
        stop: Callable[[str, str, str, str], Awaitable[None]] | None = None,
        routed: dict[str, Routes] | None = None,
        pre_route: Callable[[str, dict[str, Any]], Awaitable[bool | str]] | None = None,
        turn: Callable[[str], asyncio.Future[Any] | None] | None = None,
        host_env: dict[str, dict[str, str]] | None = None,
        builtin: bool = False,
        bot_id_outside: Callable[[str], str] | None = None,
        may_stop: Callable[[str, str, str], Awaitable[bool]] | None = None,
        deliver_group: (
            Callable[[str, str, str, list[dict[str, Any]]], Awaitable[Joined]] | None
        ) = None,
        join: Callable[[str], int] | None = None,
    ):
        """*routed* names the servers whose events are routed per session, each with its routes.

        *pre_route(bot, event)* asks before a routed event is given a session (the
        policy, and whether *bot* may have it now): True routes it, ``DROPPED``
        takes it with no session, anything else holds it.

        *turn(session_key)* answers the turn that session runs now, or None: a bot's
        shim holding a message for the session, or a routed session's queue, tries
        again when that turn ends.

        *host_env* is ``{server name: CHANNEL_* values}`` set for that server too.

        *builtin*: this host runs Kiro bot messaging's own server, which no
        ``channels`` rule governs (:class:`ServerProcess`'s ``builtin``).

        *bot_id_outside(bot_id)* names what outside the host signs in on WeCom *bot_id*
        now (the built-in WeCom channel), ``""`` for nothing: no server starts on it.

        *may_stop(server, bot, conversation)* answers whether *stop* would act on a Stop
        from there, for the one that takes a waiting message off the queue instead.

        *deliver_group(server, bot, session, events)* starts one turn with the front of
        the messages that waited (``boot.deliver_group``), and *join(server)* is how
        many one turn may take now (1 or less: one per turn). A routed server's
        events are never joined.
        """
        self.state_root = state_root
        self.deliver = deliver
        self.turn = turn
        self._cursor_stores: dict[str, CursorStore] = {}
        #: Cancels the turn running in a session, for a chat app's Stop press.
        self.stop = stop
        self.may_stop = may_stop
        self.deliver_group = deliver_group
        self.join = join
        self._server = lambda spec: ServerProcess(
            spec,
            state_root,
            resolve_env,
            permitted,
            bot_permitted,
            (host_env or {}).get(spec.name),
            builtin,
            bot_id_holder=self.bot_id_holder,
        )
        #: Servers removed but not yet reaped: their Bot ID stays theirs till then.
        self._stopping: list[ServerProcess] = []
        self._bot_id_outside = bot_id_outside
        self.servers = [self._server(s) for s in specs]
        #: ``{(server, bot): its shim's ``taking`` lock}``, held while it delivers a page.
        self._taking: dict[tuple[str, str], asyncio.Lock] = {}
        #: ``{server: its run task}``, so one server can be stopped (:meth:`apply_server`).
        self._server_tasks: dict[str, asyncio.Task[None]] = {}
        self.routed = dict(routed or {})
        self.pre_route = pre_route
        self.deliveries = {
            name: Delivery(queue_file(state_root, name), self._deliver_for(name), turn=turn)
            for name in self.routed
        }
        self._tg: asyncio.TaskGroup | None = None
        #: ``{(server, bot): its events shim's task}``, so a removed Bot's shim stops.
        self._shims: dict[tuple[str, str], asyncio.Task[None]] = {}

    def _deliver_for(self, server: str) -> Callable[[str, str, dict[str, Any]], Awaitable[Any]]:
        async def deliver(bot: str, session_key: str, event: dict[str, Any]) -> bool | str:
            # Held, not delivered, while the server is down: a Bot turn started then
            # could not answer through it, and the queue would drop the event.
            running = self.server(server)
            if running is None or not running.ready.is_set():
                return False
            if server in self.routed and bot not in running.event_keys:
                # A Bot removed from the server (deleted): what it had queued goes,
                # instead of waiting for a posting answer that never comes.
                return DROPPED
            if server in self.routed and not running.posted_now(bot):
                # A respawned server refuses the bot's tools until its posting is
                # pushed; a turn started now would fail and be taken all the same.
                return False
            return await self.deliver(server, bot, session_key, event)

        return deliver

    def server(self, name: str) -> ServerProcess | None:
        return next((s for s in self.servers if s.spec.name == name), None)

    def bot_id_holder(self, name: str, bot_id: str) -> str:
        """What signs in on WeCom *bot_id* now besides server *name*: another server
        whose child runs on it, or what *bot_id_outside* names; ``""`` for nothing."""
        if bot_id and self._bot_id_outside is not None and (held := self._bot_id_outside(bot_id)):
            return held
        return next(
            (
                s.spec.name
                for s in (*self.servers, *self._stopping)
                if s.spec.name != name and bot_id and s.signed_in_as == bot_id
            ),
            "",
        )

    def signed_in(self) -> dict[str, str]:
        """``{server: the WeCom Bot ID its last start was given}`` for each it runs."""
        return {s.spec.name: s.signed_in_as for s in self.servers if s.signed_in_as}

    def _shim(self, server: ServerProcess, bot: str, session_key: str) -> EventsShim:
        routes = self.routed.get(server.spec.name)

        async def take(event: dict[str, Any]) -> bool | str:
            if not server.ready.is_set():
                return False
            if event["data"].get("kind") == "stop" and self.stop is not None:
                # A person pressed Stop: the running turn is cancelled now, not
                # handed a "(stop)" message once it has finished.
                try:
                    await self.stop(
                        server.spec.name,
                        bot,
                        session_key,
                        str(event["data"].get("conversation_id") or ""),
                    )
                except Exception:  # noqa: BLE001 - the Stop stays unacked and is tried again
                    logger.exception("channel host: stop in %r failed", session_key)
                    return False
                return True
            if routes is not None:
                if event["data"].get("kind") == "member":
                    # Who joined or left starts no turn, so it opens no session
                    # (nor takes a seat of the Bot's session cap).
                    return True
                delivery = self.deliveries[server.spec.name]
                try:
                    if self.pre_route is not None:
                        # Asked before routing: a conversation the policy refuses
                        # opens no session and takes no seat of the Bot's cap. The
                        # delivery asks again, for a policy changed while queued.
                        allowed = await self.pre_route(bot, event)
                        if allowed is DROPPED:
                            return True
                        if allowed is not True:
                            return False
                    # Routed and queued as one step (see ``Routes.admit``). False (no
                    # session yet, a failed write): left unacked, tried again.
                    return await routes.admit(
                        bot,
                        event,
                        lambda target: delivery.put(target, bot, event),
                        lambda key: bool(delivery.queues.get(key)),
                    )
                except Exception:  # noqa: BLE001 - the event stays unacked and is tried again
                    logger.exception(
                        "channel host: routing for %s/%s failed", server.spec.name, bot
                    )
                    return False
            try:
                taken = await self.deliver(server.spec.name, bot, session_key, event)
            except Exception:  # noqa: BLE001 - the event stays unacked and is tried again
                logger.exception("channel host: delivery to %r failed", session_key)
                return False
            # DROPPED: taken off the queue but never delivered (a conversation the
            # policy or the bot's own list refuses). Passed on, so the shim knows
            # it started no turn.
            return DROPPED if taken is DROPPED else bool(taken)

        async def may_stop(event: dict[str, Any]) -> bool:
            conversation = str(event["data"].get("conversation_id") or "")
            return self.may_stop is None or await self.may_stop(server.spec.name, bot, conversation)

        async def take_group(events: list[dict[str, Any]]) -> Joined:
            if not server.ready.is_set() or self.deliver_group is None:
                return Joined(0, (), True)
            try:
                return await self.deliver_group(server.spec.name, bot, session_key, events)
            except Exception:  # noqa: BLE001 - the messages stay unacked and are tried again
                logger.exception("channel host: delivery to %r failed", session_key)
                return Joined(0, (), True)

        join = self.join if routes is None and self.deliver_group is not None else None
        return EventsShim(
            server.spec.name,
            bot,
            lambda: server.url,
            server.event_keys[bot],
            self._cursor_store(server.spec.name),
            take,
            proof=lambda: (server.start, server.secret),
            turn=lambda: self.turn(session_key) if self.turn is not None else None,
            stops=server.spec.stops,
            may_stop=may_stop,
            join=(lambda: join(server.spec.name)) if join is not None else None,
            deliver_group=take_group if join is not None else None,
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

    def _start_bot(self, tg: asyncio.TaskGroup, server: ServerProcess, bot: BotSpec) -> None:
        shim = self._shim(server, bot.name, bot.session)
        self._taking[(server.spec.name, bot.name)] = shim.taking
        self._shims[(server.spec.name, bot.name)] = tg.create_task(
            self._shim_when_ready(server, shim),
            name=f"channel-shim-{server.spec.name}-{bot.name}",
        )

    def add_bot(self, server_name: str, bot: BotSpec) -> bool:
        """Give a running server a bot it did not know at start; False when not running."""
        server = self.server(server_name)
        if server is None or self._tg is None:
            return False
        if bot.name in server.action_keys:
            return True
        server.add_bot(bot)
        self._start_bot(self._tg, server, bot)
        return True

    async def remove_bot(self, server_name: str, bot: str) -> None:
        """Take a bot away from a running server: its shim stops, its keys go."""
        server = self.server(server_name)
        if server is None:
            return
        task = self._shims.pop((server_name, bot), None)
        self._taking.pop((server_name, bot), None)
        if task is not None:
            task.cancel()
        await server.remove_bot(bot)

    def _run_server(self, tg: asyncio.TaskGroup, server: ServerProcess) -> None:
        name = server.spec.name
        self._server_tasks[name] = tg.create_task(server.run(), name=f"channel-server-{name}")
        for bot in server.spec.bots:
            self._start_bot(tg, server, bot)

    async def apply_server(self, name: str, spec: ServerSpec | None) -> None:
        """Make server *name* run *spec* from now; ``None`` stops it for good.

        A name the host does not run is started. A running one is restarted in
        place (:meth:`ServerProcess.replace`), whether or not *spec* differs from
        what it runs. Its bots' shims end and start again, since each holds its
        bot's session and key. No other server is touched. Nothing a shim had not
        taken is lost: the cursors and the server's own state are on disk.
        """
        if self._tg is None:
            raise OSError("the channel host is not running")
        await self.stop_shims(name)
        server = self.server(name)
        if spec is None:
            run = self._server_tasks.pop(name, None)
            if server is not None:
                self.servers.remove(server)
                self._stopping.append(server)
            try:
                if run is not None:
                    # Its own ``finally`` reaps the process and drops the key files.
                    run.cancel()
                    await asyncio.gather(run, return_exceptions=True)
            finally:
                if server is not None:
                    self._stopping.remove(server)
            return
        if server is None:
            server = self._server(spec)
            self.servers.append(server)
            self._run_server(self._tg, server)
            return
        await server.replace(spec)  # rename-ok: ServerProcess.replace swaps a spec, renames no file
        for bot in spec.bots:
            self._start_bot(self._tg, server, bot)

    async def stop_shims(self, name: str) -> None:
        """End server *name*'s shims, each between pages. Once this returns no
        message of that server is in flight, so its caller may change what the
        server's messages are judged by; :meth:`apply_server` starts them again."""
        for key in [k for k in self._shims if k[0] == name]:
            task = self._shims.pop(key)
            # Never in the middle of a page: a message a turn already took has its
            # cursor saved first, so the shim that follows does not deliver it again.
            # shortcut: a page that cannot finish (its chat's transcript will not
            # save) is waited for TAKING_WAIT_SECS only, then cut; that one message
            # may be delivered again once the chat can take it.
            taking = self._taking.pop(key)
            held = False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(taking.acquire(), TAKING_WAIT_SECS)
                held = True
            task.cancel()
            if held:
                taking.release()
            await asyncio.gather(task, return_exceptions=True)

    async def ui_call(self, server_name: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Call one of *server_name*'s UI tools with this host's UI key."""
        server = self.server(server_name)
        if server is None or not server.ready.is_set():
            raise OSError(f"channel server {server_name!r} is not running")
        async with McpHttpClient(server.url, server.ui_key) as client:
            return await client.call_tool(tool, args, timeout=30)

    async def bot_call(
        self, server_name: str, bot: str, tool: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        """Call one of *server_name*'s tools as *bot* itself, with the action key its
        facade holds: the server's own checks (posting, conversation policy, reply
        grants) judge it as they judge the bot's own call."""
        server = self.server(server_name)
        if server is None or not server.ready.is_set() or bot not in server.action_keys:
            raise OSError(f"channel server {server_name!r} is not running for {bot!r}")
        async with McpHttpClient(server.url, server.action_keys[bot]) as client:
            return await client.call_tool(tool, args, timeout=30)

    async def run(self) -> None:
        await asyncio.to_thread(ensure_directory, self.state_root)
        if self.routed:
            await asyncio.to_thread(ensure_directory, self.state_root / "queues")
        try:
            async with asyncio.TaskGroup() as tg:
                self._tg = tg
                for delivery in self.deliveries.values():
                    await delivery.resume()
                for server in self.servers:
                    self._run_server(tg, server)
                # Held open with no server too: one may be added later (apply_server).
                await asyncio.Event().wait()
        finally:
            self._tg = None
            self._server_tasks.clear()
            for delivery in self.deliveries.values():
                await asyncio.shield(delivery.stop())
