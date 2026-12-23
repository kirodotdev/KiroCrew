"""A pool runner's session host: the agents of a workspace lease, kept running for its clients.

The protocol is :mod:`kiro_crew.connected_servers.session_host_contract`. One
:class:`SessionHost` per ``workspace`` lease this runner holds keeps the host leg
open to the server (redialling while the lease lasts) and runs one harness
process per session over ACP in the lease (:class:`.runner_lease_shell.LeaseShell`).
Clients attach and leave; the harness, and a turn it is running, do not.

What the host does to the ACP it carries:

* ``initialize``: the first one starts the session's harness; the host tells it
  the client offers no file system or terminal, so its own tools act in the
  lease's folder. Later ones are answered from the first answer.
* ``session/new`` and ``session/load`` (``session/resume`` for a harness that serves
  that instead): the lease's folder is the ``cwd``. A
  client's MCP servers are programs on its own computer, so each one it names
  as a placeholder runs there and the harness gets a bridge to it in its place
  (:mod:`.session_mcp`); any other entry of the array is dropped. A
  ``session/load`` of the conversation the harness holds is answered at once
  with what the harness said when it was opened (:mod:`.session_open_state`),
  and so is a ``session/new`` marked ``join`` (a shared folder's member opening
  a session someone else started), with the conversation's id; the client's
  ``hello`` replay gives it what it missed. A harness that holds none (it, or
  the runner, restarted) loads it with the client's own request. A load that
  names another conversation is refused, never answered as if it were this one.
* ``session/prompt``: a prompt whose sign-in (``env``) differs from the one the
  harness runs on restarts it and loads the conversation again first, so each
  turn runs on its sender's sign-in. The sender's ``mode`` is kept for the turn.
* A harness request (a permission ask) goes to the client whose prompt runs,
  else to the sender's other clients; with none attached, ``trust`` picks the
  first allowing option and ``ask`` holds the ask until one of theirs attaches.
* The Kiro engine's request for a token is refused here: it signs in with the
  ``KIRO_API_KEY`` in its ``env`` or not at all.
* DeepSeek runs with Kiro Crew's gate in it (:mod:`.lease_deepseek`), so it asks before
  every tool call. A call that ran without a yes ends the harness
  (:mod:`kiro_crew.acp.runner_gate`).
* A harness notification is numbered, appended to ``.kirocrew-host/history.jsonl``
  in the lease's folder (so a snapshot keeps it) and sent to the chat whose turn it
  belongs to (:mod:`.session_readers`). What a harness says again as it loads the
  conversation is no news: it goes to the client that asked for the load, if one did.

* A chat that asks for its own Kiro Crew on the runner (``crew``) gets one
  (:mod:`.session_crew`), and its tools come from it. That gateway attaches to the
  conversation as one more client (:mod:`.session_attach`), so a turn it starts, such
  as a session's report, runs on the same harness. One prompt runs at a time: another
  client's waits for the running turn to end.

A sign-in the server keeps (``relayed``) reaches no process here: the harness, and a
chat's own Kiro Crew, get a placeholder, and their model requests go to the server to be
signed in (:mod:`.session_sign_ins`). Any other lives only in this process's memory, the
harness's environment and that gateway's.
The sender's ``secrets`` are put in place before the harness starts
(:mod:`.lease_secrets`). One that changed or went is taken back at once: a harness
that still runs on it is stopped when it has no turn, else when its turn ends, and
the next prompt starts it again with the conversation loaded.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets as random_secrets
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Optional

import aiohttp

from kiro_crew import platform_compat
from kiro_crew.acp.kas_transport import (
    KAS_AUTH_CALLBACK_ERROR_CODE,
    METHOD_KAS_AUTH_GET_ACCESS_TOKEN,
    with_relay_endpoints,
)
from kiro_crew.acp.runner_gate import GateLedger, say_held
from kiro_crew.acp.structured_error_data import SESSION_HOST_REFUSAL_DATA
from kiro_crew.agent_sdk.joined_session_rules import needs_rules
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.kirocrew_server.sandboxes import lease_deepseek, lease_kas_engine, session_open_state
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_attach import (
    LocalClients,
    reads_unprompted_turns,
    turn_ended_note,
)
from kiro_crew.kirocrew_server.sandboxes.session_crew import (
    YOLO_UNTIL,
    LeaseCrew,
    yolo_changed,
    yolo_until,
)
from kiro_crew.kirocrew_server.sandboxes.session_live_turn import LiveTurn
from kiro_crew.kirocrew_server.sandboxes.session_mcp import McpTunnels, placeholders
from kiro_crew.kirocrew_server.sandboxes.session_readers import Readers, is_everyones
from kiro_crew.kirocrew_server.sandboxes.session_sign_ins import HarnessEnv, SessionSignIns
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener

logger = logging.getLogger(__name__)

HOST_DIR = ".kirocrew-host"
HISTORY_FILE = "history.jsonl"
SESSIONS_FILE = "sessions.json"
#: The tool servers each conversation was last opened with, as its client named them.
TOOLS_FILE = "session-tools.json"
#: The most history frames one hello replays.
MAX_REPLAY = 5000
REDIAL_MIN = 1.0
REDIAL_MAX = 30.0
#: How often a host with work going says so again (``session_channel.TOUCH_SECONDS``).
BEAT_SECONDS = 30.0
_LINE_LIMIT = contract.MAX_FRAME_BYTES
_NOT_SHARED = "no Kiro sign-in was shared with this server"
#: The longest history line read back. The file is in the lease, where the agent may
#: write it, so a line no frame could have made is skipped, not held.
_RECORD_CAP = contract.MAX_FRAME_BYTES + contract.MAX_ADDED_BYTES
_ALLOW_KINDS = ("allow_once", "allow_always")


def harness_argv(harness: str, *, in_container: bool = False) -> list[str]:
    """How ``harness`` (a stored backend id: ``kas``, ``claude``, ...) serves ACP on stdio.

    Blocking on the runner itself: Kiro's engine may have to be installed, and
    DeepSeek's gate is written.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_KAS,
        ACP_BACKEND_LAUNCH,
        ACP_BACKEND_PROCESS_NAMES,
        backend_from_stored,
    )

    backend = backend_from_stored(harness)
    if not isinstance(backend, str):
        raise SandboxError(f"unknown harness {harness!r}")
    if backend == ACP_BACKEND_KAS:
        return lease_kas_engine.container_argv() if in_container else lease_kas_engine.engine_argv()
    if backend == ACP_BACKEND_DEEPSEEK:
        return lease_deepseek.container_argv() if in_container else lease_deepseek.runner_argv()
    launch = ACP_BACKEND_LAUNCH.get(backend)
    if launch is not None:
        return [launch.binary, *launch.acp_args]
    binary = ACP_BACKEND_PROCESS_NAMES.get(backend)
    if binary is None:
        raise SandboxError(f"unknown harness {harness!r}")
    return [binary]


def gated(harness: str) -> bool:
    """Whether ``harness`` asks only because Kiro Crew's gate is composed into it."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_DEEPSEEK, backend_from_stored

    return backend_from_stored(harness) == ACP_BACKEND_DEEPSEEK


@dataclass
class _Turn:
    client: str
    member: str
    mode: str
    request_id: Any
    #: Who reads it (``session_readers.Readers.of``).
    reader: str
    #: Other clients of its sender that were given one of its asks: they read on.
    asked: set[str] = field(default_factory=set)


@dataclass
class _Session:
    key: str
    harness: str
    proc: Optional[asyncio.subprocess.Process] = None
    env: HarnessEnv = field(default_factory=HarnessEnv)
    #: The member whose sign-in ``env`` is.
    env_member: str = ""
    #: The secrets' environment its harness was started with.
    secret_env: dict[str, str] = field(default_factory=dict)
    init_result: Any = None
    acp_session: str = ""
    #: What the running harness answered when it opened ``acp_session``, kept
    #: current; ``None`` while that harness does not hold the conversation.
    opened: Optional[dict[str, Any]] = None
    #: Setting requests on their way to the harness, by host request id.
    settings: dict[int, dict[str, Any]] = field(default_factory=dict)
    next_id: int = 1
    #: host request id -> (client id, the client's own id); ``None`` client: the host's.
    pending: dict[int, tuple[Optional[str], Any]] = field(default_factory=dict)
    waiters: dict[int, "asyncio.Future[dict[str, Any]]"] = field(default_factory=dict)
    turn: Optional[_Turn] = None
    #: ``turn`` while it runs, then the one that ended: what the agent says between
    #: turns (a background job it reports) is said to whoever asked last.
    last_turn: Optional[_Turn] = None
    #: Every reader that sent it a frame.
    spoke: set[str] = field(default_factory=set)
    #: The request for the conversation back that the harness is answering, and the client that asked for
    #: it; ``None`` client: the host's own.
    loading: Optional[tuple[int, Optional[str]]] = None
    #: Requests of the running harness no client has answered yet, by the host's id.
    asks: dict[int, dict[str, Any]] = field(default_factory=dict)
    #: The harness's own id of each of ``asks``.
    ask_ids: dict[int, Any] = field(default_factory=dict)
    reader: Optional["asyncio.Task[None]"] = None
    #: The last of what the harness wrote to stderr, and any stdout line that is no
    #: ACP frame (``docker exec`` reports a missing program there), named when it
    #: fails to start.
    stderr_tail: bytes = b""
    #: The bridged ``mcpServers`` the conversation was opened with, sent again when
    #: a restarted harness loads it back.
    mcp_servers: list[Any] = field(default_factory=list)
    #: The placeholders it was last opened with, before the runner restarted.
    saved_tools: list[Any] = field(default_factory=list)
    #: The client that last sent a frame for this session: tool calls outside a
    #: turn are carried by it.
    last_client: str = ""
    #: Prompts that came while another client's turn ran: ``(client, member, frame)``.
    queue: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    #: The person whose client last spoke for it: whose turns its own Kiro Crew runs.
    member: str = ""
    #: The harness's last ``usage_update``, repeated when a turn's end is told.
    usage: dict[str, Any] = field(default_factory=dict)
    #: What the chat says about itself for its own Kiro Crew (``contract.FIELD_CREW``).
    about: Optional[dict[str, Any]] = None
    #: Whether ``mcp_servers`` was asked of the chat's own Kiro Crew.
    own_tools: bool = False
    #: What a runtime that joins the running turn is told of it.
    live: LiveTurn = field(default_factory=LiveTurn)
    #: What the running harness asked and was allowed, for one that Kiro Crew's gate is in.
    gate: Optional[GateLedger] = None


class SessionHost:
    """The sessions of one workspace lease, and its host leg to the server."""

    def __init__(
        self,
        lease_id: str,
        shell: LeaseShell,
        url: str,
        token: Callable[[], str],
        *,
        argv_for: Optional[Callable[[str], list[str]]] = None,
    ) -> None:
        self.lease_id = lease_id
        self.shell = shell
        self.url = url
        self.token = token
        self.argv_for = argv_for or partial(harness_argv, in_container=shell.engine is not None)
        self.sessions: dict[str, _Session] = {}
        self.clients: dict[str, str] = {}  # client id -> member id
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.dir = shell.folder / HOST_DIR
        self.seq = 0
        self._task: Optional["asyncio.Task[None]"] = None
        self._beat: Optional["asyncio.Task[None]"] = None
        self._crew_busy = False
        self._stopping = asyncio.Event()
        self._write = asyncio.Lock()
        self._locks: dict[str, asyncio.Lock] = {}
        #: The next ask's id. A harness counts its own from the start each time it
        #: starts, so an answer to an old ask would be taken for a new one's; begun at
        #: random, since a runner that restarted must not repeat its last ones either.
        self._next_ask = random_secrets.randbelow(2**40)
        self.local = LocalClients(self)
        self.readers = Readers(self)
        self.mcp = McpTunnels(shell, self._send, self._mcp_route, self.local.serve)
        self.sign_ins = SessionSignIns(shell, model_url(url), token)
        self.crew = LeaseCrew(lease_id, shell, self.dir, self._send, self.sign_ins)
        #: The secrets in place (as the server last sent them) and their environment.
        self._secrets: Optional[list[Any]] = None
        self._secret_env: dict[str, str] = {}
        self._secrets_lock = asyncio.Lock()

    # -- lifecycle --------------------------------------------------------------------------
    def start(self, http: aiohttp.ClientSession) -> None:
        mkdirs_owner_only(self.dir)
        self.seq = self._last_seq()
        self._task = asyncio.ensure_future(self._start(http))
        self._beat = asyncio.ensure_future(self._beat_forever())

    async def _start(self, http: aiohttp.ClientSession) -> None:
        try:
            await self.mcp.start(self.dir)
        except OSError as exc:
            # The chat still runs; only its tools are missing.
            logger.warning("lease %s: tool servers unavailable (%s)", self.lease_id, exc)
        try:
            await self.sign_ins.start(self.dir)
        except OSError as exc:
            # A chat whose sign-in stays on the server says so when it starts its harness.
            logger.warning("lease %s: no way for model requests (%s)", self.lease_id, exc)
        await self._dial_forever(http)

    async def _beat_forever(self) -> None:
        """Say again, while work goes on, that it does: the server reads silence as idle."""
        while True:
            await asyncio.sleep(BEAT_SECONDS)
            was, self._crew_busy = self._crew_busy, await self.crew.busy()
            if was or self._crew_busy or any(s.turn for s in self.sessions.values()):
                with contextlib.suppress(Exception):
                    await self._send_state()

    async def stop(self) -> None:
        self._stopping.set()
        for task in (self._task, self._beat):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        for session in list(self.sessions.values()):
            await self._kill(session)
        await self.crew.stop()
        await self.mcp.stop()
        await self.sign_ins.stop()

    async def _dial_forever(self, http: aiohttp.ClientSession) -> None:
        delay = REDIAL_MIN
        while not self._stopping.is_set():
            try:
                async with http.ws_connect(
                    self.url,
                    headers={
                        "Authorization": f"Bearer {self.token()}",
                        contract.RELAYS_HEADER: "1",
                    },
                    max_msg_size=contract.MAX_FRAME_BYTES + contract.MAX_ADDED_BYTES,
                    heartbeat=25.0,
                ) as ws:
                    self.ws, delay = ws, REDIAL_MIN
                    await self._send_state()
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            # Each frame in its own task: a harness starting for one
                            # session must not hold up an answer to another's ask.
                            # A session's own frames keep their order (its lock).
                            _keep(asyncio.ensure_future(self._on_frame(msg.data)))
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                            break
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                logger.info("lease %s: host leg lost (%s)", self.lease_id, type(exc).__name__)
            finally:
                self.ws = None
                self.clients.clear()
                await self.mcp.host_leg_lost()
                await self.crew.host_leg_lost()
                await self._pass_on_asks()
            if self._stopping.is_set():
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, REDIAL_MAX)

    # -- frames from clients ----------------------------------------------------------------
    async def _on_frame(self, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except (ValueError, RecursionError):
            return
        if not isinstance(frame, dict):
            return
        if frame.get("type") == contract.TYPE_LEFT:
            left = frame.get("client")
            if isinstance(left, str):
                self.clients.pop(left, None)
                await self.mcp.client_left(left)
                await self.crew.client_left(left)
                await self._pass_on_asks()
            return
        client, member = frame.get("client"), frame.get("member")
        if not isinstance(client, str) or not isinstance(member, str):
            return
        if frame.get("type") == contract.TYPE_CREW:
            # Before anything waits: a stream's frames keep their order. A client that
            # only streams is nobody to ask: it never joins ``clients``.
            if frame.get("op") == contract.CREW_ABOUT:
                # In the background: the gateway may take a while to take it in.
                self.keep(self._chat_changed(client, frame))
                return
            await self.crew.on_frame(client, frame)
            return
        new_client = client not in self.clients
        self.clients[client] = member
        self.readers.note(client, member, frame)
        if frame.get("type") == contract.TYPE_HELLO:
            await self._replay(client, frame.get("since"))
            await self._send_state()
            return
        if new_client:
            await self._send_state()
        if frame.get("type") == contract.TYPE_MCP:
            await self.mcp.on_frame(client, frame)
            return
        if frame.get("type") != contract.TYPE_ACP:
            return
        try:
            msg = frame.get("msg")
            if isinstance(msg, dict) and msg.get("method") is None and msg.get("id") is not None:
                await self._on_acp(client, member, frame)
                return
            key = frame.get("session")
            lock = self._locks.setdefault(key if isinstance(key, str) else "", asyncio.Lock())
            async with lock:
                await self._on_acp(client, member, frame)
        except (SandboxError, OSError) as exc:
            await self._refuse(client, frame, str(exc))

    async def _on_acp(self, client: str, member: str, frame: dict[str, Any]) -> None:
        key, msg = frame.get("session"), frame.get("msg")
        if not isinstance(key, str) or not isinstance(msg, dict):
            return
        session = self.sessions.get(key)
        harness = frame.get("harness")
        if session is None:
            if not isinstance(harness, str):
                await self._error(client, contract.CODE_BAD_FRAME, "Name the session's harness.")
                return
            session = self.sessions[key] = _Session(key, harness)
            session.acp_session = self._saved_sessions().get(key, "")
            # A client that stayed dialed while the runner restarted prompts without
            # loading first, so the conversation comes back with the tools it had.
            session.saved_tools = self._saved_tools(key)
        if client not in self.local.clients:
            session.last_client, session.member = client, member
            session.spoke.add(self.readers.of(client, member))
        env = HarnessEnv.of(frame)
        secrets = frame.get(contract.FIELD_SECRETS)
        changed = isinstance(secrets, list) and await self._sync_secrets(secrets)
        if contract.FIELD_COPIES in frame:
            self.crew.copies = frame[contract.FIELD_COPIES] is True
        if isinstance(frame.get(contract.FIELD_CREW), dict):
            await self._note_crew(session, frame[contract.FIELD_CREW], env, changed)
        elif frame.get(contract.FIELD_TOOLS) == contract.TOOLS_COMPUTER:
            session.about = None
        method, msg_id = msg.get("method"), msg.get("id")
        if method is None and msg_id is not None:
            # The client's answer to the harness's ask.
            ask = session.asks.pop(msg_id, None)
            if ask is not None:
                own_id = session.ask_ids.pop(msg_id)
                if session.proc is not None:
                    if session.gate is not None:
                        session.gate.answered(ask, msg)
                    await self._to_harness(session, {**msg, "id": own_id})
            return
        if method == "initialize":
            await self._ensure(session, env)
            await self._reply(client, key, msg_id, session.init_result)
            return
        if method in session_open_state.OPENING_METHODS:
            await self._ensure(session, env)
            await self._open(session, client, frame)
            return
        if method == "session/close" and (msg.get("params") or {}).get("sessionId") == (
            session.acp_session
        ):
            # A client is done with its side. The turn that runs here goes on; with none,
            # the harness lets go of the conversation until somebody opens it again.
            if session.turn is None and session.opened is not None:
                session.opened = None
                await self._call(session, method, msg["params"])
            await self._reply(client, key, msg_id, {})
            return
        if method == "session/prompt" and session.turn is not None:
            if session.turn.client != client and session.proc is not None:
                session.queue.append((client, member, frame))
                return
        if method == "session/cancel" and session.queue:
            await self._drop_queued(session, client)
        if method == "session/prompt":
            if (
                env is not None
                and session.proc is not None
                and (env != session.env or session.secret_env != self._secret_env)
            ):
                await self._restart(session, env)
            await self._ensure(session, env)
            await self._restore(session)
            mode = frame.get("mode")
            session.turn = session.last_turn = _Turn(
                client,
                member,
                mode if mode in contract.MODES else contract.MODE_ASK,
                msg_id,
                self.readers.of(client, member),
            )
            if session.gate is not None:
                # It says nowhere that a turn starts.
                session.live.begin()
            await self._send_state()
        else:
            await self._ensure(session, env)
            await self._restore(session)
        if msg_id is None:
            await self._to_harness(session, msg)
            return
        host_id = session.next_id
        session.next_id += 1
        session.pending[host_id] = (client, msg_id)
        if method in session_open_state.SETTING_METHODS:
            session.settings[host_id] = msg
        await self._to_harness(session, {**msg, "id": host_id})

    # -- the sender's secrets ---------------------------------------------------------------
    async def _sync_secrets(self, secrets: list[Any]) -> bool:
        """Put ``secrets`` in place; whether they are other ones than before."""
        async with self._secrets_lock:
            if secrets == self._secrets:
                return False
            try:
                self._secret_env = await asyncio.to_thread(self.shell.secrets.apply, secrets)
            except OSError as exc:
                # The chat still runs; only its secrets are missing. The next frame tries again.
                logger.warning("lease %s: secrets not placed (%s)", self.lease_id, exc)
                self._secret_env, self._secrets = {}, None
            else:
                self._secrets = secrets
        for session in list(self.sessions.values()):
            self._stop_outdated_soon(session)
        return True

    def _outdated(self, session: _Session) -> bool:
        """Whether its harness runs on a secret that changed or was taken back."""
        return session.proc is not None and any(
            self._secret_env.get(name) != value for name, value in session.secret_env.items()
        )

    def _stop_outdated_soon(self, session: _Session) -> None:
        if session.turn is None and self._outdated(session):
            _keep(asyncio.ensure_future(self._stop_outdated(session)))

    async def _stop_outdated(self, session: _Session) -> None:
        async with self._locks.setdefault(session.key, asyncio.Lock()):
            if session.turn is None and self._outdated(session):
                await self._kill(session)

    async def _open(self, session: _Session, client: str, frame: dict[str, Any]) -> None:
        """Answer a client's ``session/new``, ``session/load`` or ``session/resume``."""
        key, msg = session.key, frame["msg"]
        method, msg_id = msg["method"], msg.get("id")
        params = await self._servers(session, dict(msg.get("params") or {}))
        params["cwd"] = self.shell.home
        load = method in session_open_state.RESTORING_METHODS
        held = session.acp_session
        if load and held:
            if params.setdefault("sessionId", held) != held:
                raise SandboxError("this chat's runner has moved on to another conversation")
            if session.opened is not None:
                moved = session.own_tools and session.about is None
                toolless = params["mcpServers"] and (not session.mcp_servers or moved)
                if session.turn is not None or not toolless:
                    await self._reply(client, key, msg_id, session.opened)
                    return
                # Loaded back with no tool servers, or with those of a Kiro Crew the
                # chat does not ask for. A harness takes them only as it opens a
                # conversation: a new one opens it with this client's.
                await self._restart(session, session.env)
                await self._ensure(session, None)
        elif held and frame.get(contract.FIELD_JOIN) is True:
            # A second person opening a shared folder's session joins the
            # conversation it already has instead of starting one.
            if session.opened is None:
                self._take_tools(session, msg, params)
                await self._restore(session)
            await self._reply(client, key, msg_id, {**(session.opened or {}), "sessionId": held})
            return
        self._take_tools(session, msg, params)
        answer = await self._call(session, method, params, client)
        result = answer.get("result")
        if isinstance(result, dict):
            conversation = params.get("sessionId") if load else result.get("sessionId")
            session.acp_session = str(conversation or "")
            session.opened = session_open_state.opened(result)
            if session.acp_session != held:
                self._save_session(key, session.acp_session)
                if self.crew.running:
                    # Before the client may prompt: the agent's first tool call can
                    # already write to the board, which is kept under this id.
                    await self._adopt(session)
        await self._send(
            {"type": "acp", "session": key, "msg": {**answer, "id": msg_id}, "to": client}
        )

    # -- the harness ------------------------------------------------------------------------
    async def _ensure(self, session: _Session, env: Optional[HarnessEnv]) -> None:
        if session.proc is not None and session.proc.returncode is None:
            return
        if session.reader is not None:
            # Its end clears what the last harness left open, which must not be this one's.
            await asyncio.wait({session.reader}, timeout=_READER_END_SECONDS)
            await self._kill(session)
        if env is not None:
            self._sign_in(session, env)
        argv = await asyncio.to_thread(self.argv_for, session.harness)
        sign_in, first_line = dict(session.env), b""
        if session.env.relayed:
            sign_in = self.sign_ins.keep(session.key, session.harness, session.env)
            # In a container the engine's own start reads the address from its environment.
            if self.shell.engine is None:
                argv = with_relay_endpoints(argv, sign_in)
            argv = self.sign_ins.argv(argv)
            first_line = self.sign_ins.key(session.key).encode("ascii") + b"\n"
        session.stderr_tail = b""
        session.opened = session.loading = None
        session.gate = GateLedger() if gated(session.harness) else None
        session.settings.clear()
        try:
            session.secret_env = dict(self._secret_env)
            # The harness's own sign-in wins over a secret of the same name.
            session.proc = await self.shell.start(
                argv,
                {**session.secret_env, **sign_in},
                line_limit=_LINE_LIMIT,
                harness=session.harness,
            )
        except FileNotFoundError as exc:
            raise SandboxError(
                f"the {session.harness} harness is not installed on this runner "
                f"({argv[0]} was not found)"
            ) from exc
        proc = session.proc
        if first_line and proc.stdin is not None:
            proc.stdin.write(first_line)
        session.reader = asyncio.ensure_future(self._read(session, proc))
        answer = await self._call(
            session,
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
            },
        )
        if "error" in answer:
            error = answer["error"]
            detail = error.get("message") if isinstance(error, dict) else None
            tail = session.stderr_tail.decode("utf-8", "replace").strip()[-300:]
            if detail == _EXITED and await _exit_code(proc) == 127:
                # The shell or a container's exec found no such program: what it
                # printed names it ("executable file not found in $PATH").
                raise SandboxError(
                    f"the {session.harness} harness is not installed on this runner: "
                    f"{tail or argv[0] + ' was not found'}"
                )
            if tail:
                detail = f"{detail or error}: {tail}"
            raise SandboxError(
                f"the {session.harness} harness did not start on this runner: {detail or error}"
            )
        result = answer.get("result")
        session.init_result = result if session.gate is None else say_held(result)

    async def _restore(self, session: _Session) -> None:
        """Have a restarted harness take the conversation back before it is used."""
        if not session.acp_session or session.opened is not None:
            return
        if session.saved_tools and not session.mcp_servers:
            tools = await self._servers(session, {"mcpServers": session.saved_tools})
            session.mcp_servers = tools["mcpServers"]
            session.own_tools = session.about is not None
        answer = await self._call(
            session,
            session_open_state.restoring_method(session.harness),
            {
                "sessionId": session.acp_session,
                "cwd": self.shell.home,
                "mcpServers": session.mcp_servers,
            },
        )
        session.opened = session_open_state.opened(answer.get("result"))
        if session.opened is None:
            logger.warning(
                "lease %s: the harness did not load its conversation back (%s)",
                self.lease_id,
                answer.get("error"),
            )

    async def _restart(self, session: _Session, env: HarnessEnv) -> None:
        await self._kill(session)
        self._sign_in(session, env)

    @staticmethod
    def _sign_in(session: _Session, env: HarnessEnv) -> None:
        session.env = env
        session.env_member = session.member

    async def stop_held(self) -> None:
        """Stop the agents that hold a sign-in themselves."""
        for session in list(self.sessions.values()):
            async with self._locks.setdefault(session.key, asyncio.Lock()):
                if session.env and not session.env.relayed:
                    session.env, session.env_member = HarnessEnv(), ""
                    await self._kill(session)

    async def stop_member(self, member: str) -> None:
        """Stop the agents that run on ``member``'s sign-in, and drop what they asked."""
        for session in list(self.sessions.values()):
            # First, so that a turn that ends does not start one of theirs.
            session.queue = [q for q in session.queue if q[1] != member]
            # Once without the session's lock, which an agent that hangs as it starts
            # holds, and once with it, for one that was being started meanwhile.
            await self._stop_if_theirs(session, member)
            async with self._locks.setdefault(session.key, asyncio.Lock()):
                await self._stop_if_theirs(session, member)

    async def _stop_if_theirs(self, session: _Session, member: str) -> None:
        turn = session.turn
        if session.env_member == member or (turn is not None and turn.member == member):
            session.env, session.env_member = HarnessEnv(), ""
            await self._kill(session)

    async def _kill(self, session: _Session) -> None:
        proc, session.proc = session.proc, None
        if proc is not None and proc.returncode is None:
            await self.shell.stop(proc)
        if session.reader is not None:
            session.reader.cancel()
            await asyncio.gather(session.reader, return_exceptions=True)
            session.reader = None

    async def _call(
        self,
        session: _Session,
        method: str,
        params: dict[str, Any],
        client: Optional[str] = None,
    ) -> dict[str, Any]:
        """The harness's answer to the host's own request, made for ``client`` if any."""
        host_id = session.next_id
        session.next_id += 1
        waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        session.waiters[host_id] = waiter
        session.pending[host_id] = (None, None)
        if method in session_open_state.RESTORING_METHODS:
            session.loading = (host_id, client)
        await self._to_harness(
            session, {"jsonrpc": "2.0", "id": host_id, "method": method, "params": params}
        )
        return await waiter

    async def _to_harness(self, session: _Session, msg: dict[str, Any]) -> None:
        proc = session.proc
        if proc is None or proc.stdin is None:
            raise SandboxError("the harness is not running")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}).encode("utf-8") + b"\n")
        with contextlib.suppress(ConnectionError):
            await proc.stdin.drain()

    async def _read(self, session: _Session, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        stderr = asyncio.ensure_future(_drain(proc.stderr, session))
        why = "The agent on this runner stopped before it answered."
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except ValueError:
                    # Longer than any frame may be: dropped, and the harness read on.
                    continue
                if not line:
                    break
                msg: Any = None
                with contextlib.suppress(ValueError, RecursionError):
                    msg = json.loads(line)
                if isinstance(msg, dict):
                    issue = self._past_gate(session, msg)
                    if issue:
                        logger.error("lease %s: %s; stopping the harness", self.lease_id, issue)
                        why = f"{issue}, so it was stopped. Send the message again to go on."
                        self.keep(self.shell.stop(proc, 0.0))
                        break
                    await self._from_harness(session, msg)
                elif line.strip():
                    session.stderr_tail = (session.stderr_tail + line)[-_STDERR_TAIL:]
        finally:
            session.asks.clear()
            session.ask_ids.clear()
            session.live.clear()
            # What it printed as it died (``command not found``) names why it did.
            # Cancelled here, it still clears the rest.
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(stderr), 1.0)
            stderr.cancel()
            abandoned = session.proc is proc
            if abandoned:
                session.proc = None
            for host_id, waiter in list(session.waiters.items()):
                if not waiter.done():
                    waiter.set_result({"error": {"code": -32000, "message": _EXITED}})
                session.waiters.pop(host_id, None)
            for host_id, (client, client_id) in list(session.pending.items()):
                if client is not None:
                    await self._send(
                        {
                            "type": "acp",
                            "session": session.key,
                            "msg": {
                                "jsonrpc": "2.0",
                                "id": client_id,
                                "error": {
                                    "code": -32000,
                                    "message": why,
                                    "data": SESSION_HOST_REFUSAL_DATA,
                                },
                            },
                            "to": client,
                        }
                    )
            session.pending.clear()
            if session.turn is not None and session.gate is not None:
                await self._tell_turn_ended(session, session.turn.client, [], True)
            session.turn = None
            with contextlib.suppress(Exception):
                await self._send_state()
            self._run_queued(session)
            if abandoned and await _exit_code(proc) is None:
                # Nobody reads it any more, and the next turn starts another.
                await asyncio.to_thread(platform_compat.kill_process_tree, proc.pid)

    @staticmethod
    def _past_gate(session: _Session, msg: dict[str, Any]) -> str:
        """Why the harness must stop on ``msg``: it ran a call Kiro Crew did not allow."""
        if session.gate is None or session.loading is not None or msg.get("id") is not None:
            return ""
        return session.gate.issue(msg)

    async def _from_harness(self, session: _Session, msg: dict[str, Any]) -> None:
        method, msg_id = msg.get("method"), msg.get("id")
        if method is None and msg_id is not None:
            route = session.pending.pop(msg_id, None) if isinstance(msg_id, int) else None
            if route is None:
                return
            if session.loading is not None and session.loading[0] == msg_id:
                session.loading = None
            waiter = session.waiters.pop(msg_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(msg)
                return
            setting = session.settings.pop(msg_id, None)
            if setting is not None and session.opened is not None:
                session_open_state.note_answer(session.opened, setting, msg)
            client, client_id = route
            answer = {
                "type": "acp",
                "session": session.key,
                "msg": {**msg, "id": client_id},
                "to": client,
            }
            if (
                session.turn is not None
                and session.turn.request_id == client_id
                and session.turn.client == client
            ):
                # Read before anything is awaited: the next turn may start meanwhile.
                readers = self.readers.turn_readers(session)
                session.turn = None
                # A Kiro engine says itself that a turn ended, unless it broke off. DeepSeek
                # never does.
                broke_off = session.live.running
                session.live.clear()
                self._run_queued(session)
                await self._send(answer)
                await self._send_state()
                await self._tell_turn_ended(session, client, readers, broke_off)
            else:
                await self._send(answer)
            self._stop_outdated_soon(session)
            return
        if method == METHOD_KAS_AUTH_GET_ACCESS_TOKEN and msg_id is not None:
            # Never a client's to answer: its own sign-in would travel to this runner.
            # Refused, the engine ends the turn as signed out, which the chat's card fixes.
            refusal = {"code": KAS_AUTH_CALLBACK_ERROR_CODE, "message": _NOT_SHARED}
            await self._to_harness(session, {"id": msg_id, "error": refusal})
            return
        if method is not None and msg_id is not None:
            await self._ask(session, msg)
            return
        if method is not None:
            update = (msg.get("params") or {}).get("update")
            if isinstance(update, dict) and update.get("sessionUpdate") == "usage_update":
                session.usage = update
            if session.opened is not None:
                session_open_state.note_update(session.opened, msg)
            if session.loading is None and needs_rules(session.harness):
                session.live.note(msg)
            await self._publish(session, msg)

    async def _ask(self, session: _Session, msg: dict[str, Any]) -> None:
        """A harness request: to the turn's client, else the sender's, else the turn's mode."""
        turn = session.turn
        if session.gate is not None:
            session.gate.asked(msg)
        own_id, ask_id = msg["id"], self._next_ask
        self._next_ask += 1
        msg = {**msg, "id": ask_id}
        session.asks[ask_id], session.ask_ids[ask_id] = msg, own_id
        targets = []
        if turn is not None and turn.client in self.clients:
            targets = [turn.client]
        elif turn is not None:
            # A turn the chat's own Kiro Crew started is asked about where the person
            # is, on the chat itself, before that Kiro Crew decides it.
            targets = [c for c, m in self.clients.items() if m == turn.member]
            if not targets and turn.client in self.local.clients:
                targets = [turn.client]
        if turn is not None and targets:
            turn.asked.update(targets)
            for client in targets:
                await self._send({"type": "acp", "session": session.key, "msg": msg, "to": client})
            return
        if turn is not None and turn.mode == contract.MODE_TRUST:
            answer = _trusting_answer(msg)
            if answer is not None:
                if session.gate is not None:
                    session.gate.answered(msg, answer)
                session.asks.pop(ask_id, None)
                session.ask_ids.pop(ask_id, None)
                await self._to_harness(session, {**answer, "id": own_id})
                return
        # ``ask`` with nobody here: held until one of the sender's clients says hello,
        # or answered by the chat's own Kiro Crew, whose own rules decide it.
        await self.local.offer_ask(session, msg)

    async def _publish(self, session: _Session, msg: dict[str, Any]) -> None:
        frame: dict[str, Any] = {"type": "acp", "session": session.key, "msg": msg}
        everyones = is_everyones(msg)
        if session.loading is not None and not everyones:
            # The conversation so far, said again: not part of any turn.
            client = session.loading[1]
            if client is not None:
                await self._send({**frame, "to": client})
            return
        # Sent under the lock too: a client being replayed the history gets this after it.
        async with self._write:
            self.seq += 1
            frame["seq"] = self.seq
            turn = session.last_turn
            kept = frame if everyones or turn is None else {**frame, "reader": turn.reader}
            with open(
                self.dir / HISTORY_FILE, "a", encoding="utf-8", opener=owner_only_opener
            ) as f:
                f.write(json.dumps(kept) + "\n")
            readers = None if everyones else self.readers.turn_readers(session)
            if readers is None:
                await self._send(frame)
                return
            for client in (*readers, *self.local.of(session.key)):
                await self._send({**frame, "to": client})

    def _mcp_route(self, key: str) -> Optional[str]:
        """The client a session's tool call goes to: the person whose turn it is.

        Their prompting client, else another of theirs; with no turn running, the
        client that last spoke for the session. ``None`` when the turn's sender has
        no client attached: a tool call never acts as someone else.
        """
        session = self.sessions.get(key)
        if session is None:
            return None
        turn = session.turn
        if turn is not None:
            if turn.client in self.clients:
                return turn.client
            return next((c for c, m in self.clients.items() if m == turn.member), None)
        return session.last_client if session.last_client in self.clients else None

    # -- the chat's own Kiro Crew -------------------------------------------------------------
    async def _note_crew(
        self,
        session: _Session,
        about: dict[str, Any],
        env: Optional[HarnessEnv],
        secrets_changed: bool,
    ) -> None:
        """Keep what the chat says about itself; tell its gateway when that changed."""
        before, had = session.about, session.env
        session.about = {
            **(before or {}),
            **about,
            YOLO_UNTIL: yolo_until(about.get(contract.CREW_YOLO)),
        }
        if not self.crew.running:
            if session.opened is not None:
                # It stopped under a running chat: its tools find it on the same port,
                # and it is told about the chat again.
                self.keep(self._adopt(session, env))
            else:
                self.crew.begin(session.harness, session.about)
            return
        told = ("title", "mode")
        if before is None:
            return
        ruled = before.get(contract.CREW_RULES) != session.about.get(contract.CREW_RULES)
        if session.opened is None and not ruled:
            return
        news = any(before.get(k) != session.about.get(k) for k in told) or yolo_changed(
            before.get(YOLO_UNTIL, 0.0), session.about[YOLO_UNTIL]
        )
        if ruled or news or secrets_changed or env not in (None, had):
            await self._adopt(session, env)

    async def _chat_changed(self, client: str, frame: dict[str, Any]) -> None:
        """Take in what a chat says of itself between its prompts, then say it holds."""
        key, about = frame.get("session"), frame.get(contract.FIELD_CREW)
        session = self.sessions.get(key) if isinstance(key, str) else None
        # One the host does not run says it again as it starts.
        if session is not None and session.about is not None and isinstance(about, dict):
            async with self._locks.setdefault(session.key, asyncio.Lock()):
                await self._note_crew(session, about, None, False)
        await self._send(
            {
                "type": contract.TYPE_CREW,
                "op": contract.CREW_ABOUT,
                "id": frame.get("id"),
                "to": client,
            }
        )

    async def _adopt(
        self, session: _Session, env: Optional[HarnessEnv] = None, *, wake: bool = False
    ) -> dict[str, dict[str, Any]]:
        if session.about is None or not self.mcp.address:
            return {}
        return await self.crew.adopt(
            session.key,
            session.harness,
            self._secret_env,
            env if env is not None else session.env,
            session.about,
            connect=self.mcp.address,
            key=self.mcp.token,
            conversation=session.acp_session,
            wake=wake,
        )

    async def _servers(self, session: _Session, params: dict[str, Any]) -> dict[str, Any]:
        """``params`` with the conversation's tool servers as the harness starts them."""
        return self.mcp.rewrite(session.key, params, await self._adopt(session))

    async def _pass_on_asks(self) -> None:
        """Offer the asks the person's last client left unanswered to the chat's own Kiro Crew."""
        for session in list(self.sessions.values()):
            turn = session.turn
            if turn is None or any(m == turn.member for m in self.clients.values()):
                continue
            for ask in list(session.asks.values()):
                await self.local.offer_ask(session, ask)

    @staticmethod
    def keep(work: Any) -> None:
        """Run ``work`` in the background, held until it ends."""
        _keep(asyncio.ensure_future(work))

    async def _tell_turn_ended(
        self,
        session: _Session,
        prompted_by: str,
        readers: Optional[list[str]],
        broke_off: bool,
    ) -> None:
        """Tell the clients that only read a turn that it ended."""
        told = self.local.of(session.key)
        if reads_unprompted_turns(session.harness):
            told = [*(self.clients if readers is None else readers), *told]
        elif not broke_off:
            return
        note = turn_ended_note(session.acp_session, session.usage)
        for client in [c for c in told if c != prompted_by]:
            await self._send({"type": "acp", "session": session.key, "msg": note, "to": client})

    def _run_queued(self, session: _Session) -> None:
        """Start the next prompt that waited for a turn to end."""
        if session.queue:
            client, member, frame = session.queue.pop(0)

            async def run() -> None:
                async with self._locks.setdefault(session.key, asyncio.Lock()):
                    try:
                        await self._on_acp(client, member, frame)
                    except (SandboxError, OSError) as exc:
                        await self._refuse(client, frame, str(exc))

            _keep(asyncio.ensure_future(run()))

    async def _drop_queued(self, session: _Session, client: str) -> None:
        """Answer ``client``'s own waiting prompts as cancelled."""
        mine = [q for q in session.queue if q[0] == client]
        session.queue = [q for q in session.queue if q[0] != client]
        for _client, _member, frame in mine:
            await self._reply(
                client, session.key, frame["msg"].get("id"), {"stopReason": "cancelled"}
            )

    # -- to the server ----------------------------------------------------------------------
    async def _send(self, frame: dict[str, Any]) -> None:
        if await self.local.took(frame):
            return
        self.readers.keep_answer(frame)
        ws = self.ws
        if ws is None or ws.closed:
            return
        with contextlib.suppress(Exception):
            await ws.send_str(json.dumps(frame))

    async def _reply(self, client: str, key: str, msg_id: Any, result: Any) -> None:
        await self._send(
            {
                "type": "acp",
                "session": key,
                "msg": {"jsonrpc": "2.0", "id": msg_id, "result": result},
                "to": client,
            }
        )

    async def _refuse(self, client: str, frame: dict[str, Any], message: str) -> None:
        """Tell ``client`` its frame failed: a request gets its own error answer, so
        the client's call ends instead of waiting; anything else, an error frame."""
        msg, key = frame.get("msg"), frame.get("session")
        if isinstance(msg, dict) and msg.get("method") and msg.get("id") is not None:
            await self._send(
                {
                    "type": "acp",
                    "session": key,
                    "msg": {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "error": {
                            "code": -32000,
                            "message": (message[:1].upper() + message[1:])[:500],
                            "data": SESSION_HOST_REFUSAL_DATA,
                        },
                    },
                    "to": client,
                }
            )
            return
        await self._error(client, contract.CODE_HARNESS, message)

    async def _error(self, client: str, code: str, message: str) -> None:
        await self._send(
            {"type": contract.TYPE_ERROR, "code": code, "message": message[:500], "to": client}
        )

    async def _send_state(self) -> None:
        await self._send(
            {
                "type": contract.TYPE_STATE,
                "sessions": {
                    k: {"harness": s.harness, "running": s.turn is not None}
                    for k, s in self.sessions.items()
                },
                contract.FIELD_CREW_RUNNING: self.crew.running,
                contract.FIELD_CREW_BUSY: self._crew_busy,
            }
        )

    async def _replay(self, client: str, since: Any) -> None:
        """Give a client what it missed, then what goes on: nothing new is sent before."""
        async with self._write:
            await self._replay_history(client, since)
            missed = self.readers.back(client)
        for frame in missed:
            await self._send(frame)
        # Asks held for this member reach the client that just came back.
        member = self.clients.get(client, "")
        reader = self.readers.of(client, member)
        for session in self.sessions.values():
            turn = session.turn
            if turn is None or turn.member != member:
                continue
            if turn.reader != reader and turn.client in self.clients:
                continue
            if session.asks:
                turn.asked.add(client)
            for ask in session.asks.values():
                await self._send({"type": "acp", "session": session.key, "msg": ask, "to": client})

    async def _replay_history(self, client: str, since: Any) -> None:
        member = self.clients.get(client, "")
        after = since if isinstance(since, int) and not isinstance(since, bool) else 0
        path = self.dir / HISTORY_FILE
        if path.is_file():
            kept: list[str] = []
            with open(path, "rb") as f:
                for line in bounded_records(f, path, cap=_RECORD_CAP):
                    try:
                        frame = json.loads(line)
                        seq = frame.get("seq", 0)
                    except (ValueError, AttributeError, RecursionError):
                        continue
                    if not isinstance(seq, int) or seq <= after:
                        continue
                    if self.readers.missed(client, member, frame):
                        kept.append(line)
                        del kept[:-MAX_REPLAY]
            for line in kept:
                frame = json.loads(line)
                frame.pop("reader", None)
                await self._send({**frame, "to": client})

    # -- files ------------------------------------------------------------------------------
    def _last_seq(self) -> int:
        path = self.dir / HISTORY_FILE
        last = 0
        if path.is_file():
            with open(path, "rb") as f:
                for line in bounded_records(f, path, cap=_RECORD_CAP):
                    with contextlib.suppress(ValueError, AttributeError, RecursionError):
                        seq = json.loads(line).get("seq", 0)
                        if isinstance(seq, int):
                            last = max(last, seq)
        return last

    def _saved(self, name: str) -> dict[str, Any]:
        try:
            return self._saved_for_update(name)
        except OSError:
            return {}

    def _saved_for_update(self, name: str) -> dict[str, Any]:
        """What ``name`` holds. One that is there and cannot be read raises, so that
        a write never puts one chat's row in place of every chat's."""
        try:
            saved = json.loads((self.dir / name).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, RecursionError):
            return {}
        return saved if isinstance(saved, dict) else {}

    def _keep(self, name: str, key: str, value: Any) -> None:
        """Set ``key`` in ``name``. The chat goes on when it cannot be kept: only a
        restarted harness reads it."""
        try:
            self._save(name, {**self._saved_for_update(name), key: value})
        except OSError as exc:
            logger.warning("lease %s: %s was not saved (%s)", self.lease_id, name, exc)

    def _save(self, name: str, saved: dict[str, Any]) -> None:
        tmp = self.dir / f"{name}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8", opener=owner_only_opener) as f:
            json.dump(saved, f)
        replace_with_retry(tmp, self.dir / name)

    def _saved_sessions(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in self._saved(SESSIONS_FILE).items()}

    def _saved_tools(self, key: str) -> list[Any]:
        tools = self._saved(TOOLS_FILE).get(key)
        return tools if isinstance(tools, list) else []

    def _take_tools(self, session: _Session, msg: dict[str, Any], params: dict[str, Any]) -> None:
        """Keep the tool servers a client opened ``session`` with, for a later restart."""
        session.mcp_servers = params["mcpServers"]
        session.own_tools = session.about is not None
        tools = placeholders((msg.get("params") or {}).get("mcpServers"))
        if tools != self._saved_tools(session.key):
            self._keep(TOOLS_FILE, session.key, tools)

    def _save_session(self, key: str, acp_session: str) -> None:
        self._keep(SESSIONS_FILE, key, acp_session)


def _trusting_answer(msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The answer ``trust`` gives a permission ask: its first allowing option."""
    if msg.get("method") != "session/request_permission":
        return None
    params = msg.get("params")
    options = params.get("options") if isinstance(params, dict) else None
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("kind") in _ALLOW_KINDS:
            return {
                "id": msg["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": option.get("optionId")}},
            }
    return None


#: How much of a harness's stderr is kept to name a failed start.
_STDERR_TAIL = 2048

#: How long a stopped harness's output is read on before the next one starts.
_READER_END_SECONDS = 3.0

#: What a request the harness never answered fails with when it exits.
_EXITED = "the harness exited"


async def _exit_code(proc: Any) -> Optional[int]:
    """``proc``'s exit status, waiting a moment for it; ``None`` if it runs on.

    127 is what a shell or ``docker exec`` exits with when it found no such command.
    """
    with contextlib.suppress(asyncio.TimeoutError, Exception):
        await asyncio.wait_for(proc.wait(), 2.0)
    code = getattr(proc, "returncode", None)
    return code if isinstance(code, int) else None


async def _drain(stream: Optional[asyncio.StreamReader], session: _Session) -> None:
    if stream is None:
        return
    while chunk := await stream.read(65536):
        session.stderr_tail = (session.stderr_tail + chunk)[-_STDERR_TAIL:]


_TASKS: set["asyncio.Future[Any]"] = set()


def _keep(task: "asyncio.Future[Any]") -> None:
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def model_url(host_leg: str) -> str:
    """Where the server that ``host_leg`` dials takes the lease's model requests."""
    scheme, _, rest = host_leg.partition("://")
    return f"{'https' if scheme == 'wss' else 'http'}://{rest.removesuffix('/host')}/model/"


def host_url(server: str, lease_id: str) -> str:
    return "ws" + server[4:] + contract.HOST_PATH.format(lease_id=lease_id)


__all__ = ["HISTORY_FILE", "HOST_DIR", "SessionHost", "harness_argv", "host_url"]
