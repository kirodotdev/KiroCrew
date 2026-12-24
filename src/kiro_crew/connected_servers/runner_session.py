"""A chat whose agent runs on a connected server's runner pool: the gateway's half.

Choosing a server's pool in the composer's environment picker binds the chat to
that pool (provider ``connected_server_pool``, :mod:`.pool_choices`). Its first start
asks the server for a ``workspace`` lease on the pool, signed in as the person
who connected the server, and records the lease on the chat's choice row, so the
chat stays on that lease (and that runner's folder) for good. The runner hosts
the agent (``kirocrew_server.sandboxes.session_host``): the harness runs there, in
the lease's folder, on the person's own harness sign-in, and
keeps running while this computer sleeps.

Here the chat's runtime starts no harness. Its harness command is replaced by the
loopback pipe client every remote session uses
(``kiro_crew.remote_session.client --pipe``), and :class:`RunnerSessionRelay`
carries what that pipe says over the session channel
(:mod:`.session_host_contract`): each ACP line becomes an ``acp`` frame naming
this chat's session, the harness and the chat's approval mode, and the host's
frames for it come back as ACP lines. The chat's MCP servers run here, in the
pipe client (:mod:`.runner_mcp_tunnel`), and their lines ride the same channel
as ``mcp`` frames, carried on the pipe as ``contract.PIPE_MCP_METHOD`` notices.
A dropped channel is redialled with
``hello`` naming the last numbered frame seen, so nothing the agent did meanwhile
is lost; a turn the runner finished while the gateway was away arrives then.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import aiohttp

from kiro_crew.acp.structured_error_data import SESSION_HOST_REFUSAL_DATA
from kiro_crew.connected_servers import lease_secrets, pool_client, runner_crew
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.client import USER_AGENT, ServerRefused
from kiro_crew.connected_servers.lease_secret_contract import (
    SECRET_REQUIRED_MESSAGE,
    secret_headers,
)
from kiro_crew.connected_servers.pool_choices import parse_choice_id
from kiro_crew.session_environment import (
    SessionEnvironmentUnavailable,
    report_runner_availability,
    report_start_stage,
)

logger = logging.getLogger(__name__)

#: How long a first start waits for the server to put the lease on a runner.
PLACE_WAIT_SECONDS = 600.0
LEASE_POLL_SECONDS = 2.0
REDIAL_MIN = 1.0
REDIAL_MAX = 20.0
_LINE_LIMIT = contract.MAX_FRAME_BYTES
#: How long the runner may take to answer a request that starts the agent
#: (:data:`_START_METHODS`) before the chat's start fails with a reason. Under the
#: runtime's own ``initialize`` timeout (``constants.INITIALIZE_TIMEOUT_SECS``), so
#: the person reads this reason, not a bare "timed out".
START_ANSWER_SECONDS = 75.0
#: How soon a start request the server dropped (its runner's session host was not
#: connected yet) is sent again.
HOST_ABSENT_RETRY_SECONDS = 2.0
#: What the server answers the dial itself with when it will not take this chat: a
#: sign-in it does not know, or a lease this person may not open.
_DIAL_REFUSED = (401, 403, 404)
_START_METHODS = ("initialize", "session/new", "session/load", "session/resume")
#: What an ``mcp`` frame carries down to the pipe client.
_MCP_FIELDS = ("channel", "op", "server", "name", "line")
_PLACED = ("active", "held")
_WAITING = ("waiting", "starting", "parked", "saving")


@dataclass
class PreparedRunnerSession:
    """A chat placed on a server runner: where its agent runs and how to reach it."""

    server_id: str
    server_name: str
    url: str
    lease_id: str
    session_key: str
    pool_name: str
    #: Shown where a remote session names its environment.
    profile_name: str = ""
    profile_id: str = ""
    workdir: str = ""
    workspace: str = ""
    created: bool = False
    runner_name: str = ""
    relays: list["RunnerSessionRelay"] = field(default_factory=list)
    #: The key the channel names this chat by, when it is not derived from the
    #: chat's own: a shared folder's session (:mod:`.folder_choices`).
    wire_key: str = ""
    #: A ``session/new`` joins the conversation the host already holds for the key
    #: (a shared folder's session someone else started), instead of starting one.
    join: bool = False
    #: Context the chat's first prompt starts with: turns of a shared folder's
    #: session that people ran on their own computers, which the runner's session
    #: has not seen (:func:`.mirror.seed_text`).
    seed: str = ""
    #: Shown when attaching to the lease (:mod:`.lease_secrets`); a shared folder's has none.
    lease_secret: str = field(default="", repr=False)

    @property
    def session_key_wire(self) -> str:
        return self.wire_key or session_key_wire(self.session_key)


async def _token(server_id: str) -> str:
    from kiro_crew.connected_servers import store

    conn = await asyncio.to_thread(store.connection, server_id)
    if conn is None:
        raise SessionEnvironmentUnavailable(
            "this chat runs on a Kiro Crew Server this computer is no longer "
            "signed in to; connect it again in Settings > Session Environments"
        )
    return conn.token


async def prepare_runner_session(
    choices: Any, session_key: str, owner_key: str, choice_id: str
) -> PreparedRunnerSession:
    """The chat's lease on its pool, asked for on its first start and waited on until placed."""
    from kiro_crew.connected_servers import store

    parsed = parse_choice_id(choice_id)
    if parsed is None:
        raise SessionEnvironmentUnavailable("this chat's runner pool choice is not readable")
    server_id, pool_id = parsed
    row = await asyncio.to_thread(store.server, server_id)
    if row is None:
        raise SessionEnvironmentUnavailable(
            "the Kiro Crew Server this chat runs on is no longer connected; "
            "connect it again in Settings > Session Environments. The chat stays on its runner"
        )
    token = await _token(server_id)
    placement = await asyncio.to_thread(choices.placement, owner_key)
    lease_id = placement.get("lease", "")
    created = False
    lease: Optional[dict[str, Any]] = None
    try:
        if lease_id:
            lease = await pool_client.get_lease(row["url"], token, lease_id)
            if lease.get("state") in ("ended", "failed"):
                # Its folder is gone with it (no snapshot kept it): start anew.
                await asyncio.to_thread(lease_secrets.forget, row["url"], lease_id)
                lease, lease_id = None, ""
        if lease is None:
            if owner_key != session_key:
                raise SessionEnvironmentUnavailable(
                    "This subagent's parent chat has not started on its runner yet. Start "
                    "the parent chat first."
                )
            from kiro_crew.connected_servers import idle

            asked = await asyncio.to_thread(idle.lease_fields, server_id)
            # No label: administrators read it (a runner's page, the audit log), so the
            # chat's title stays on this computer and the portal names the lease by kind.
            body = {"kind": "workspace", "pools": [pool_id], **asked}
            if placement.get("fork_from"):
                # A chat asked to start in a copy of its starter's sandbox.
                body["fork_from"] = placement["fork_from"]
            lease = await pool_client.request_lease(row["url"], token, body)
            lease_id = str(lease.get("id") or "")
            created = True
            await asyncio.to_thread(
                choices.set,
                owner_key,
                choice_id,
                "connected_server_pool",
                placement={**placement, "server": server_id, "pool": pool_id, "lease": lease_id},
            )
        secret = await asyncio.to_thread(lease_secrets.recall, row["url"], lease_id)
        if lease.get("needs_secret") and not secret:
            raise SessionEnvironmentUnavailable(SECRET_REQUIRED_MESSAGE)
        if lease.get("state") in ("held", "parked", "saving"):
            lease = await pool_client.change_lease(row["url"], token, lease_id, "resume")
        lease = await _wait_placed(row["url"], token, lease_id, lease, session_key)
        if placement.get("fork_from"):
            # It has its copy. Until here a lease that failed asks for one again, so
            # the chat never starts in an empty sandbox instead.
            await asyncio.to_thread(
                choices.set,
                owner_key,
                choice_id,
                "connected_server_pool",
                placement={
                    **{k: v for k, v in placement.items() if k != "fork_from"},
                    "server": server_id,
                    "pool": pool_id,
                    "lease": lease_id,
                },
            )
    except ServerRefused as exc:
        raise SessionEnvironmentUnavailable(
            f"{row['name']} would not run this chat: {exc}"
        ) from exc
    pool_name = str(lease.get("pool_name") or pool_id)
    runner_name = str(lease.get("runner_name") or "")
    return PreparedRunnerSession(
        server_id=server_id,
        server_name=row["name"],
        url=row["url"],
        lease_id=lease_id,
        session_key=session_key,
        pool_name=pool_name,
        profile_name=f"{pool_name} on {row['name']}",
        profile_id=choice_id,
        workspace=runner_name or pool_name,
        created=created,
        runner_name=runner_name,
        lease_secret=secret,
    )


_AVAILABILITY_COUNTS = ("runners_online", "capacity", "in_use", "free", "position")
_MAX_POOL_NAME = 128


def availability_of(lease: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The server's reading of what a waiting lease waits on, in the shape the chat
    shows, or ``None`` when the server sent none or it is unreadable.
    """
    raw = lease.get("availability")
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {"pool": str(raw.get("pool") or "")[:_MAX_POOL_NAME]}
    for name in _AVAILABILITY_COUNTS:
        value = raw.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        out[name] = value
    out["autoscales"] = raw.get("autoscales") is True
    wait = raw.get("typical_wait_seconds")
    out["typical_wait_seconds"] = (
        float(wait)
        if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait >= 0
        else None
    )
    return out


def _no_runner(availability: Optional[dict[str, Any]]) -> bool:
    """No runner online, and the pool brings none up by itself."""
    return (
        availability is not None
        and availability["runners_online"] == 0
        and not availability["autoscales"]
    )


async def _wait_placed(
    url: str, token: str, lease_id: str, lease: dict[str, Any], session_key: str
) -> dict[str, Any]:
    deadline = time.monotonic() + PLACE_WAIT_SECONDS
    saving = False
    while lease.get("state") not in _PLACED:
        state = lease.get("state")
        if state == "parked":
            if not saving:
                # Asked back, and put away again: the server says why.
                detail = str(lease.get("detail") or "its runner could not be brought back")
                raise SessionEnvironmentUnavailable(f"this chat's files are kept, but: {detail}")
            # Its folder was still being saved when it was asked back.
            lease = await pool_client.change_lease(url, token, lease_id, "resume")
            saving = False
            continue
        saving = state == "saving"
        if state not in _WAITING:
            detail = str(lease.get("detail") or lease.get("end_reason") or state)
            raise SessionEnvironmentUnavailable(f"the chat's runner lease {state}: {detail}")
        # One waiting for a copy of a sandbox waits on no runner: its own is being made.
        in_line = state == "waiting" and not lease.get("forked_from")
        report_start_stage(session_key, "waiting_for_runner" if in_line else "provisioning")
        availability = availability_of(lease) if state == "waiting" else None
        if availability is not None:
            # Read on every poll, so the chat says at once that the pool is empty
            # and keeps the place in line current.
            report_runner_availability(session_key, availability)
        if time.monotonic() > deadline:
            if _no_runner(availability):
                raise SessionEnvironmentUnavailable(
                    "no runner came online in this pool; pick another pool, or start a "
                    "runner for this one"
                )
            raise SessionEnvironmentUnavailable(
                "no runner in this pool took the chat in time; try again, or pick another pool"
            )
        await asyncio.sleep(LEASE_POLL_SECONDS)
        lease = await pool_client.get_lease(url, token, lease_id)
    return lease


# -- the relay -----------------------------------------------------------------------------


class RunnerSessionRelay:
    """A loopback port the chat's pipe client dials, carried over the session channel."""

    def __init__(
        self,
        prepared: PreparedRunnerSession,
        harness: str,
        mode: str = contract.MODE_ASK,
        *,
        token: Optional[bytes] = None,
    ) -> None:
        from kiro_crew.remote_session.relay import new_token

        self.prepared = prepared
        self.harness = harness
        self.mode = mode if mode in contract.MODES else contract.MODE_ASK
        self.name = "rs-" + os.urandom(6).hex()
        self._token = token or new_token()
        self.token_path: Optional[Path] = None
        self._server: Optional[asyncio.base_events.Server] = None
        self.port = 0
        self.seq = 0
        self._tasks: set[asyncio.Future[Any]] = set()
        #: Requests sent up and not answered yet: ``json.dumps(id)`` -> (frame, sent at).
        self._pending: dict[str, tuple[dict[str, Any], float]] = {}
        #: The chat's governance files, for its own Kiro Crew on the runner
        #: (:func:`.runner_crew.policy_files`); ``None`` leaves its tools here.
        self.policy: Optional[dict[str, Any]] = None
        #: The chat keeps its Kiro Crew tools on this computer, and the runner is told
        #: so: it may have given the agent its own (:func:`.runner_crew.tools_stay_here`).
        self.tools_here = False
        #: What a Kiro or DeepSeek chat's agent may do as its next message starts
        #: (``contract.CREW_RULES``).
        self._rules: Optional[dict[str, Any]] = None
        #: Sent once, ahead of the first prompt's own content.
        self._seed = prepared.seed
        #: The runner's session host went away: it knows this relay again only once
        #: it says hello again.
        self._host_left = False
        #: The person was told their last message failed, so what the agent still says
        #: to it is not shown: nothing here would read that turn to its end.
        self._gave_up = False

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=_LINE_LIMIT)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self.port

    def write_token(self, directory: Path) -> Path:
        from kiro_crew.remote_session.relay import write_token_file

        path = Path(directory) / f"{self.name}.relay"
        if path != self.token_path:
            write_token_file(path, self._token)
            self.token_path = path
        return path

    def client_argv(self, python: str) -> list[str]:
        """The command a runtime starts in place of the harness."""
        from kiro_crew import platform_compat

        assert self.token_path is not None, "write_token first"
        return platform_compat.isolated_python_argv(
            "-P",
            "-m",
            "kiro_crew.remote_session.client",
            "--pipe",
            f"127.0.0.1:{self.port}",
            "--token-file",
            str(self.token_path),
            "--mcp-tunnel",
            executable=python,
        )

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.token_path is not None:
            with contextlib.suppress(OSError):
                self.token_path.unlink()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            offered = await asyncio.wait_for(reader.readline(), 10)
            if offered.strip() != self._token:
                return
            await self._carry(reader, writer)
        except (asyncio.TimeoutError, ConnectionError):
            return
        finally:
            if task is not None:
                self._tasks.discard(task)
            with contextlib.suppress(Exception):
                writer.close()

    async def _carry(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Pipe lines up and frames down, redialling the channel until the pipe ends."""
        outbox: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
        #: Set by each pipe line, so a refused channel is dialed again at once for it.
        said = asyncio.Event()

        async def read_pipe() -> None:
            while line := await reader.readline():
                with contextlib.suppress(ValueError, RecursionError):
                    msg = json.loads(line)
                    if isinstance(msg, dict):
                        if msg.get("method") == "session/prompt" and self._says_rules():
                            self._rules = await runner_crew.agent_rules(self.prepared.session_key)
                        frame = self._frame(msg)
                        if msg.get("method") and msg.get("id") is not None:
                            self._pending[json.dumps(msg["id"])] = (frame, time.monotonic())
                        outbox.put_nowait(frame)
                        said.set()
            outbox.put_nowait(None)
            said.set()

        pipe = asyncio.ensure_future(read_pipe())
        watchdog = asyncio.ensure_future(self._watch_start(writer))
        delay = REDIAL_MIN
        held: Optional[dict[str, Any]] = None
        try:
            while True:
                refused = False
                said.clear()
                try:
                    token = await _token(self.prepared.server_id)
                    async with aiohttp.ClientSession(trust_env=False) as http:
                        async with client_leg(
                            http,
                            self.prepared.url,
                            token,
                            self.prepared.lease_id,
                            self.prepared.lease_secret,
                        ) as ws:
                            delay = REDIAL_MIN
                            await ws.send_str(json.dumps(self._hello()))
                            # A new leg is a new client to the host: the servers the
                            # last one ran answer nobody now.
                            await _reset_tool_servers(writer)
                            held = await self._session(ws, outbox, writer, held)
                            if held is None and pipe.done():
                                return
                except (
                    aiohttp.ClientError,
                    asyncio.TimeoutError,
                    OSError,
                    SessionEnvironmentUnavailable,
                ) as exc:
                    logger.info(
                        "runner session %s: channel lost (%s)", self.name, type(exc).__name__
                    )
                    reason = self._dial_refusal(exc)
                    refused = bool(reason)
                    if refused:
                        held = None
                        if await self._refuse_waiting(writer, outbox, reason):
                            return
                if pipe.done() and outbox.empty() and held is None:
                    return
                if refused:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(said.wait(), delay)
                else:
                    await asyncio.sleep(delay)
                delay = min(delay * 2, REDIAL_MAX)
        finally:
            pipe.cancel()
            watchdog.cancel()
            await asyncio.gather(pipe, watchdog, return_exceptions=True)

    async def _session(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        outbox: "asyncio.Queue[Optional[dict[str, Any]]]",
        writer: asyncio.StreamWriter,
        held: Optional[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        """Run one channel connection; a frame it could not send, to send on the next."""

        async def up() -> Optional[dict[str, Any]]:
            frame = held
            while True:
                if frame is None:
                    frame = await outbox.get()
                    if frame is None:
                        return None
                try:
                    await ws.send_str(json.dumps(frame))
                except (ConnectionError, RuntimeError):
                    return frame
                frame = None

        async def down() -> None:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                        return
                    continue
                with contextlib.suppress(ValueError, RecursionError):
                    frame = json.loads(msg.data)
                    if isinstance(frame, dict):
                        await self._deliver(frame, writer, outbox)

        sender = asyncio.ensure_future(up())
        receiver = asyncio.ensure_future(down())
        try:
            await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            receiver.cancel()
            if not sender.done():
                sender.cancel()
            await asyncio.gather(sender, receiver, return_exceptions=True)
        if sender.done() and not sender.cancelled():
            return sender.result()
        return None

    def _frame(self, msg: dict[str, Any]) -> dict[str, Any]:
        if msg.get("method") == contract.PIPE_MCP_METHOD and isinstance(msg.get("params"), dict):
            # A tool server's line from the pipe client (runner_mcp_tunnel).
            return {
                **msg["params"],
                "type": contract.TYPE_MCP,
                "session": self.prepared.session_key_wire,
            }
        frame: dict[str, Any] = {
            "type": contract.TYPE_ACP,
            "session": self.prepared.session_key_wire,
            "harness": self.harness,
            "msg": msg,
        }
        if msg.get("method") == "session/prompt":
            frame["mode"] = self.mode
            self._gave_up = False
            if self._seed:
                frame["msg"] = _with_seed(msg, self._seed)
                self._seed = ""
        elif msg.get("method") == "session/new" and self.prepared.join:
            frame[contract.FIELD_JOIN] = True
        about = self._about(str(msg.get("method") or ""))
        if about is not None:
            frame[contract.FIELD_CREW] = about
        elif self.tools_here and msg.get("method") in _START_METHODS:
            frame[contract.FIELD_TOOLS] = contract.TOOLS_COMPUTER
        return self._named(frame)

    def _hello(self) -> dict[str, Any]:
        return self._named({"type": contract.TYPE_HELLO, "since": self.seq})

    def _named(self, frame: dict[str, Any]) -> dict[str, Any]:
        """``frame`` with this relay's name, where other people talk in the session too."""
        return {**frame, contract.FIELD_NAME: self.name} if self.prepared.wire_key else frame

    def _about(self, method: str) -> Optional[dict[str, Any]]:
        """What the chat says about itself, for its own Kiro Crew on the runner."""
        if self.policy is None or method not in contract.ENV_METHODS:
            return None
        about = runner_crew.about(self.prepared.session_key)
        if about is None:
            return None
        if method in _START_METHODS:
            return {**about, "policy": self.policy}
        if method == "session/prompt" and self._says_rules():
            return {**about, contract.CREW_RULES: self._rules}
        return about

    def _says_rules(self) -> bool:
        """Whether its agent has limits only Kiro Crew enforces: the engine asks, and
        is never told of them."""
        from kiro_crew.agent_sdk.joined_session_rules import needs_rules

        return self.policy is not None and needs_rules(self.harness)

    async def _deliver(
        self,
        frame: dict[str, Any],
        writer: asyncio.StreamWriter,
        outbox: "Optional[asyncio.Queue[Optional[dict[str, Any]]]]" = None,
    ) -> None:
        kind = frame.get("type")
        if kind == contract.TYPE_STATE:
            if self._host_left and outbox is not None:
                self._host_left = False
                outbox.put_nowait(self._hello())
            # A server that passes ``crew`` frames says so on every state.
            if (
                self.policy is not None
                and frame.get(contract.TYPE_CREW) is True
                and frame.get(contract.FIELD_CREW_RUNNING) is True
            ):
                runner_crew.serving(
                    self.prepared.session_key, self.prepared.server_id, self.prepared.lease_id
                )
            return
        if kind == contract.TYPE_ERROR:
            await self._on_error(frame, writer, outbox)
            return
        if frame.get("session") != self.prepared.session_key_wire:
            return
        if kind == contract.TYPE_MCP:
            # For one of the chat's tool servers, which the pipe client runs.
            params = {k: frame[k] for k in _MCP_FIELDS if k in frame}
            note = {"jsonrpc": "2.0", "method": contract.PIPE_MCP_METHOD, "params": params}
            writer.write(json.dumps(note).encode("utf-8") + b"\n")
            await writer.drain()
            return
        if kind != contract.TYPE_ACP:
            return
        seq = frame.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            if seq <= self.seq:
                return
            self.seq = seq
            if self._gave_up:
                return
        msg = frame.get("msg")
        if isinstance(msg, dict):
            if msg.get("method") is None and msg.get("id") is not None:
                if self._pending.pop(json.dumps(msg["id"]), None) is None and "to" in frame:
                    # An answer already given (a start request sent twice).
                    return
            writer.write(json.dumps(msg).encode("utf-8") + b"\n")
            await writer.drain()

    async def _on_error(
        self,
        frame: dict[str, Any],
        writer: asyncio.StreamWriter,
        outbox: "Optional[asyncio.Queue[Optional[dict[str, Any]]]]",
    ) -> None:
        """A refusal from the server or the runner: never left to hang the chat.

        The runner's session host not being connected yet is the one refusal that
        passes: the server dropped the frame, so a start request still unanswered is
        sent again shortly, until :data:`START_ANSWER_SECONDS` runs out. Any other
        refusal answers every request still waiting with its message.
        """
        code, message = frame.get("code"), str(frame.get("message") or "")
        logger.info("runner session %s: %s (%s)", self.name, message, code)
        if code == contract.CODE_HOST_ABSENT:
            self._host_left = bool(self.prepared.wire_key)
            starts = [
                pending
                for pending, _sent in self._pending.values()
                if pending.get("msg", {}).get("method") in _START_METHODS
            ]
            if starts and outbox is not None:
                await asyncio.sleep(HOST_ABSENT_RETRY_SECONDS)
                for pending in starts:
                    outbox.put_nowait(pending)
            return
        if code != contract.CODE_NOT_SHARED:
            message = f"{self.prepared.server_name} refused it: {message}"
        await self._fail_pending(writer, message)

    def _dial_refusal(self, exc: BaseException) -> str:
        """Why the server will not open the channel at all, or ``""`` when it may yet."""
        if isinstance(exc, SessionEnvironmentUnavailable):
            return str(exc)
        if not isinstance(exc, aiohttp.WSServerHandshakeError) or exc.status not in _DIAL_REFUSED:
            return ""
        name = self.prepared.server_name
        if exc.status == 401:
            return (
                f"{name} no longer accepts this computer's sign-in; "
                "connect it again in Settings > Session Environments"
            )
        if self.prepared.wire_key:
            # The server answers both the same, so neither is claimed alone.
            return "This chat is no longer shared with you, or its runner has ended."
        return f"{name} no longer has the runner this chat runs on."

    async def _refuse_waiting(
        self,
        writer: asyncio.StreamWriter,
        outbox: "asyncio.Queue[Optional[dict[str, Any]]]",
        reason: str,
    ) -> bool:
        """Answer what waits on a channel the server will not open; whether the pipe ended.

        The unsent frames go too: a message the person was told failed must not run
        once the channel opens again.
        """
        ended = False
        while not outbox.empty():
            ended = outbox.get_nowait() is None or ended
        await self._fail_pending(writer, reason)
        return ended

    async def _fail_pending(
        self, writer: asyncio.StreamWriter, reason: str, *, starts_only: bool = False
    ) -> None:
        """Answer each request still waiting (or only the start requests) with ``reason``."""
        for key, (pending, _sent) in list(self._pending.items()):
            msg = pending.get("msg", {})
            if starts_only and msg.get("method") not in _START_METHODS:
                continue
            self._pending.pop(key, None)
            if msg.get("method") == "session/prompt" and self.prepared.wire_key:
                self._gave_up = True
            answer = {
                "jsonrpc": "2.0",
                "id": msg.get("id"),
                # A sentence for the person: the runtime shows it as it is.
                "error": {"code": -32000, "message": reason, "data": SESSION_HOST_REFUSAL_DATA},
            }
            with contextlib.suppress(ConnectionError, RuntimeError):
                writer.write(json.dumps(answer).encode("utf-8") + b"\n")
                await writer.drain()

    async def _watch_start(self, writer: asyncio.StreamWriter) -> None:
        """Fail a start request the runner has not answered in :data:`START_ANSWER_SECONDS`."""
        while True:
            await asyncio.sleep(min(START_ANSWER_SECONDS / 6, 5.0))
            now = time.monotonic()
            overdue = any(
                pending.get("msg", {}).get("method") in _START_METHODS
                and now - sent > START_ANSWER_SECONDS
                for pending, sent in self._pending.values()
            )
            if overdue:
                where = self.prepared.runner_name or self.prepared.pool_name
                await self._fail_pending(
                    writer,
                    f"{where} on {self.prepared.server_name} did not start the "
                    f"{self.harness} agent within {START_ANSWER_SECONDS:g} seconds. Check "
                    "that the runner is online and has this agent harness installed",
                    starts_only=True,
                )


def _with_seed(msg: dict[str, Any], seed: str) -> dict[str, Any]:
    """``msg`` (a ``session/prompt``) with ``seed`` as a text block ahead of its prompt."""
    params = msg.get("params")
    if not isinstance(params, dict) or not isinstance(params.get("prompt"), list):
        return msg
    prompt = params["prompt"]
    return {**msg, "params": {**params, "prompt": [{"type": "text", "text": seed}, *prompt]}}


async def _reset_tool_servers(writer: asyncio.StreamWriter) -> None:
    from kiro_crew.connected_servers.runner_mcp_tunnel import PIPE_RESET

    note = {"jsonrpc": "2.0", "method": contract.PIPE_MCP_METHOD, "params": {"op": PIPE_RESET}}
    with contextlib.suppress(ConnectionError, RuntimeError):
        writer.write(json.dumps(note).encode("utf-8") + b"\n")
        await writer.drain()


def session_key_wire(session_key: str) -> str:
    """A chat's session key as the channel carries it: ``[A-Za-z0-9._-]``, bounded."""
    return "s-" + hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:40]


def client_leg(
    http: aiohttp.ClientSession, url: str, token: str, lease_id: str, secret: str
) -> Any:
    """Dial the session channel of ``lease_id`` as its owner: a WebSocket to ``async with``."""
    return http.ws_connect(
        _ws_url(url, lease_id),
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
            **secret_headers(secret),
        },
        max_msg_size=contract.MAX_FRAME_BYTES + 4096,
        heartbeat=25.0,
        proxy=_proxy(url),
    )


def _ws_url(url: str, lease_id: str) -> str:
    return "ws" + url[4:] + contract.CLIENT_PATH.format(lease_id=lease_id)


def _proxy(url: str) -> Optional[str]:
    from kiro_crew.relay_client.proxy_env import env_proxy_for

    return env_proxy_for(url)


__all__ = [
    "PreparedRunnerSession",
    "RunnerSessionRelay",
    "client_leg",
    "prepare_runner_session",
    "session_key_wire",
]
