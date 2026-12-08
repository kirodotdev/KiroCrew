"""``kirocrew mcp serve``: the person's Bots as tools of an MCP client outside Kiro Crew.

An MCP client such as Kiro CLI or Claude Code starts this command from its own MCP
config and talks MCP to it over stdio. Each tool is a call to the running gateway's
Crew API, made as the machine owner:

* ``list_bots`` reads ``GET /v1/crew/bots``.
* ``ask_bot`` runs one turn with ``POST /v1/responses`` (``model`` is the Bot's name,
  ``stream`` on) and waits up to :data:`WAIT_SECS` for the reply.
* ``get_reply`` waits again for a turn ``ask_bot`` left running, or reads a turn that
  ended with ``GET /v1/responses/{response_id}``.

The credential is the session bearer ``kirocrew token --bearer`` prints, asked for at
``/api/token/local`` with the local secret. Every request goes through
``cli_server_peer._owner_verified_secret_urlopen``, so the secret and the bearer are
written only to a peer proven to be this install's own gateway. The command opens no
listener and adds no route or credential kind: it does what that bearer already does
from this process. A tool approval the Bot's turn raises is answered in the
dashboard; no tool here answers one.

A process that a Kiro Crew gateway started (``KIROCREW_SPAWNED``: an agent session's
MCP server, a pooled backend, an app backend) lists no tools. The Kiro global
``~/.kiro/settings/mcp.json``, where a Kiro CLI user adds this server, is merged into
Kiro Crew's own agent too, and a Bot there must not run turns as the owner.

``POST /v1/responses`` stops a turn whose caller has closed the connection, so a
thread starts each turn at the call's first step and holds its stream, with a read
deadline longer than any turn may run (:data:`STREAM_TIMEOUT_SECS`), and the turn stops
when the process ends. One process serves one client over stdio, so the turns it holds
are that client's own, and it holds a turn only while its stream is open.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Final

from kiro_crew import constants
from kiro_crew.cli_server_peer import (
    _CLI_LOOPBACK,
    _GatewayPeerRefused,
    _owner_verified_secret_urlopen,
)
from kiro_crew.config.loader import read_local_secret
from kiro_crew.config.sections_limits import CHAT_TURN_TIMEOUT_MAX
from kiro_crew.loopback_http import deadline_expired, http_error_reason
from kiro_crew.mcp_shared import DeferredTool, call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.port_resolution import resolve_client_port
from kiro_crew.validation import validate_mcp_tool_arguments

SERVER_NAME: Final = "kirocrew"
SERVER_VERSION: Final = "1.0.0"

#: How long one ``ask_bot`` or ``get_reply`` call waits for the reply before it answers
#: that the Bot is still working: under the 120 s many MCP clients give one call.
WAIT_SECS: Final = 90.0
#: How often a waiting call looks at its turn again.
POLL_SECS: Final = 0.5
#: The lifetime asked for the bearer. A new one is asked for once after a ``401``: the
#: bearer ended, or ``kirocrew logout`` revoked it.
TOKEN_TTL: Final = "1h"
#: The socket timeout of a request the gateway answers at once.
REQUEST_TIMEOUT_SECS: Final = 60.0
#: The socket timeout of a turn's stream: longer than any turn may run. The gateway
#: sends nothing while a Bot makes tool calls without reply text, and ends every turn
#: by ``agent.chat_turn_timeout_secs``, which is at most ``CHAT_TURN_TIMEOUT_MAX``.
STREAM_TIMEOUT_SECS: Final = CHAT_TURN_TIMEOUT_MAX + REQUEST_TIMEOUT_SECS
#: The most pages ``list_bots`` reads; ``GET /v1/crew/bots`` gives 100 Bots a page.
_BOT_PAGES: Final = 10
#: The shape of an id the gateway gives a response, as ``_ID_RE`` in
#: ``dashboard.crew_api_response_records`` defines it. It is copied here so this CLI
#: module imports no dashboard code. ``get_reply`` sends no other id, because one with
#: a ``/`` or ``..`` in it could name another Crew API route.
_RESPONSE_ID_RE: Final = re.compile(r"resp_[0-9a-f]{32}")
#: The gateway runs a ``POST /v1/responses`` turn in a session named ``resp-`` and the
#: hex of its ``resp_`` id (``crew_api_responses._run``). The dashboard's Sessions list
#: shows it while it runs, and Older Sessions once it has ended.
_SESSION_PREFIX: Final = "resp-"
#: The audit operations of the peer proof (``_owner_verified_secret_urlopen``).
_TOKEN_OPERATION: Final = "mcp_serve_token"
_API_OPERATION: Final = "mcp_serve_crew_api"
_TERMINAL_EVENTS: Final = frozenset(
    {"response.completed", "response.failed", "response.incomplete"}
)

_INSTRUCTIONS: Final = (
    "These tools reach the person's Kiro Crew Bots. Call list_bots for their names, "
    "then ask_bot to send one a message. When ask_bot says the Bot is still working, "
    "call get_reply with the response_id it gave. A Bot may wait for the person to "
    "approve a tool in the Kiro Crew dashboard: tell the person, and never try to "
    "approve it yourself."
)

_TOOLS: Final[list[dict[str, Any]]] = [
    {
        "name": "list_bots",
        "description": (
            "List the person's Kiro Crew Bots: each Bot's name, what it is for, and "
            "whether it is busy. Pass a name to ask_bot."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ask_bot",
        "description": (
            "Send one message to a Kiro Crew Bot and wait for its reply. The Bot works "
            "with its own memory, workspace and tools, and the chat shows in the Kiro "
            "Crew dashboard. The answer is the reply, or a response_id for get_reply "
            f"when the Bot needs more than {int(WAIT_SECS)} seconds. Pass the "
            "conversation id of an earlier reply to continue that conversation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bot": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 256,
                    "description": "The Bot's name, as list_bots gives it.",
                },
                "message": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100_000,
                    "description": "What to tell or ask the Bot.",
                },
                "conversation": {
                    "type": "string",
                    "pattern": "^conv_[0-9a-f]{1,64}$",
                    "description": (
                        "The conversation id of an earlier ask_bot answer. Leave it out "
                        "to start a new conversation."
                    ),
                },
            },
            "required": ["bot", "message"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_reply",
        "description": (
            "Wait for the reply of a Bot turn that ask_bot left running, by its "
            f"response_id. It waits up to {int(WAIT_SECS)} seconds; call it again "
            "while the Bot is still working."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "response_id": {
                    "type": "string",
                    "pattern": f"^{_RESPONSE_ID_RE.pattern}$",
                    "description": "The response_id an ask_bot answer gave.",
                },
            },
            "required": ["response_id"],
            "additionalProperties": False,
        },
    },
]
_SCHEMAS: Final = {tool["name"]: tool["inputSchema"] for tool in _TOOLS}


class _Refused(Exception):
    """A request the gateway refused or could not take; the text says why."""


def _lost(exc: BaseException) -> str:
    """What to say when the connection broke while an answer was being read."""
    return f"the connection to Kiro Crew was lost ({type(exc).__name__})"


def _reason(exc: urllib.error.HTTPError) -> str:
    """The gateway's reason for *exc*, which is then closed."""
    try:
        return http_error_reason(exc) or f"HTTP {exc.code}"
    finally:
        exc.close()


def _reply_text(response: dict[str, Any]) -> str:
    """The text of the assistant message in a ``Response``'s output."""
    parts: list[str] = []
    for item in response.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text":
                    parts.append(str(part.get("text") or ""))
    return "".join(parts)


def _events(resp: Any) -> Any:
    """The objects of a Crew API stream's ``data:`` lines, in order."""
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[len("data:") :])
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


class _Turn:
    """One turn ``ask_bot`` started, and what its stream has said so far."""

    def __init__(self, bot: str) -> None:
        self.bot = bot
        self.response_id = ""
        self.conversation_id = ""
        #: The ``Response`` the stream ended on.
        self.response: dict[str, Any] | None = None
        #: Why the stream ended without one.
        self.error = ""
        self.done = threading.Event()
        self._lock = threading.Lock()
        #: Set when a call gave up on the turn before it started. The stream is then
        #: closed as soon as the turn starts, so the gateway stops it.
        self._abandoned = False

    def run(
        self,
        start: Callable[[], Any],
        on_started: Callable[["_Turn"], None],
        on_ended: Callable[["_Turn"], None],
    ) -> None:
        """Start the turn with *start*, then hold its stream until the turn ends.

        A thread's body, so a gateway slow to answer holds no tool call. *on_started*
        runs once the turn has its ids, and *on_ended* before :attr:`done` is set.
        """
        try:
            resp = start()
        except Exception as exc:
            # A refusal says why. Any other failure must still end the call's wait.
            self.error = (
                str(exc)
                if isinstance(exc, _Refused)
                else f"the request to Kiro Crew failed ({type(exc).__name__})"
            )
            self.done.set()
            return
        self._hold(resp, on_started, on_ended)

    def abandon_unstarted(self) -> bool:
        """Give up on the turn when it has not started yet; whether it had not."""
        with self._lock:
            self._abandoned = not self.response_id
            return self._abandoned

    def _hold(
        self,
        resp: Any,
        on_started: Callable[["_Turn"], None],
        on_ended: Callable[["_Turn"], None],
    ) -> None:
        try:
            for event in _events(resp):
                kind = event.get("type")
                response = event.get("response")
                if kind == "response.created" and isinstance(response, dict):
                    with self._lock:
                        if self._abandoned:
                            self.error = "the call stopped waiting before the turn started"
                            return
                        self.response_id = str(response.get("id") or "")
                        conversation = response.get("conversation")
                        if isinstance(conversation, dict):
                            self.conversation_id = str(conversation.get("id") or "")
                    on_started(self)
                elif kind in _TERMINAL_EVENTS and isinstance(response, dict):
                    self.response = response
                    return
                elif kind == "error":
                    self.error = str(event.get("message") or "the turn could not be run")
                    return
            self.error = "the stream ended before the turn did"
        except (OSError, http.client.HTTPException) as exc:
            self.error = _lost(exc)
        finally:
            resp.close()
            on_ended(self)
            self.done.set()


def _answer(turn: _Turn, text: str, *, error: bool = False) -> str:
    """The ids that name *turn*, then *text*.

    The ids come first because a tool response over ``MAX_RESPONSE_LEN`` is cut at the
    tail. An *error* this server reports comes first instead, because the stdio loop
    reads its ``Error:`` prefix as ``isError``. A Bot's reply never does, so a reply
    that starts with ``Error:`` is still an answer.
    """
    ids = [f"bot: {turn.bot}"]
    if turn.response_id:
        ids.append(f"response_id: {turn.response_id}")
        session = _SESSION_PREFIX + turn.response_id.removeprefix("resp_")
        ids.append(f"dashboard: session {session}, in Sessions (Older Sessions once it ends)")
    if turn.conversation_id:
        ids.append(f"conversation: {turn.conversation_id} (pass it to ask_bot to continue)")
    lines = [text, "", *ids] if error else [*ids, "", text]
    return "\n".join(lines)


def _ended(turn: _Turn) -> str:
    """The answer for *turn*, which has ended."""
    response = turn.response
    if response is None and not turn.response_id:
        # Refused before it started: no turn to name.
        return f"Error: {turn.error}"
    if response is None:
        lost = turn.error or "no reason given"
        return _answer(turn, f"Error: the Bot's turn did not finish: {lost}", error=True)
    status = response.get("status")
    text = _reply_text(response)
    if status == "completed":
        return _answer(turn, text or "(The Bot sent an empty reply.)")
    if status == "failed":
        error = response.get("error")
        reason = error.get("message") if isinstance(error, dict) else None
        return _answer(
            turn, f"Error: the Bot's turn failed: {reason or 'no reason given'}", error=True
        )
    details = response.get("incomplete_details")
    reason = details.get("reason") if isinstance(details, dict) else None
    ending = f"The Bot's turn ended early ({status}{f', {reason}' if reason else ''})."
    return _answer(turn, f"{ending}\n\n{text}" if text else ending)


class _Reply(DeferredTool):
    """A call waiting for *turn* to end, for at most :data:`WAIT_SECS`.

    An ``ask_bot`` call starts its turn's *thread* at its first step. The stdio loop
    steps a call only once it has parked it, so a call the loop turns away (a full
    parked-call table) has sent nothing, and the loop's answer to try again holds.
    """

    phase = "waiting_for_bot"

    def __init__(
        self, server: "BotsServer", turn: _Turn, thread: threading.Thread | None = None
    ) -> None:
        self._server = server
        self._turn = turn
        self._thread = thread
        self._deadline = time.monotonic() + WAIT_SECS
        self._next = time.monotonic()

    def cancel(self) -> None:
        """Stop the turn if it has not started: the gateway may still be starting it."""
        self._turn.abandon_unstarted()

    def due_at(self) -> float:
        return min(self._next, self._deadline)

    def step(self) -> str | None:
        if self._thread is not None:
            self._thread.start()
            self._thread = None
        if self._turn.done.is_set():
            return _ended(self._turn)
        if time.monotonic() >= self._deadline:
            return self._server.running(self._turn)
        self._next = time.monotonic() + POLL_SECS
        return None


class BotsServer:
    """The tools of one ``kirocrew mcp serve`` process, for the one client it serves."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._lock = threading.Lock()
        self._token = ""
        #: The running turns this process started, by response id. ``get_reply`` reads
        #: an ended turn back from the gateway's record, which does not keep a reply
        #: over ``MAX_REPLY_BYTES`` (1 MiB): that reply shows only in the dashboard.
        self._turns: dict[str, _Turn] = {}

    def _not_running(self) -> _Refused:
        return _Refused(
            f"Kiro Crew is not running on port {self._port}. Start it with "
            "`kirocrew gateway`, then try again."
        )

    def _open(
        self, req: urllib.request.Request, operation: str, timeout: float = REQUEST_TIMEOUT_SECS
    ) -> Any:
        """Open *req* on the gateway. An ``HTTPError`` is raised as it is."""
        try:
            return _owner_verified_secret_urlopen(req, self._port, timeout, operation=operation)
        except urllib.error.HTTPError:
            raise
        except _GatewayPeerRefused as exc:
            raise _Refused(
                f"the process on port {self._port} could not be proven to be Kiro Crew: {exc}"
            ) from None
        except (urllib.error.URLError, OSError) as exc:
            if deadline_expired(exc):
                raise _Refused(
                    f"Kiro Crew on port {self._port} did not answer within "
                    f"{timeout:g} s. Try again in a moment."
                ) from None
            raise self._not_running() from None

    def _mint(self) -> str:
        """A new session bearer, asked for as ``kirocrew token --bearer`` asks."""
        secret = read_local_secret(self._port, dial_host=_CLI_LOOPBACK)
        if not secret:
            raise self._not_running()
        query = urllib.parse.urlencode({"ttl": TOKEN_TTL, "kind": "session"})
        req = urllib.request.Request(
            f"http://{_CLI_LOOPBACK}:{self._port}/api/token/local?{query}",
            headers={"X-Local-Secret": secret},
        )
        try:
            with self._open(req, _TOKEN_OPERATION) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            reason = _reason(exc)
            raise _Refused(f"Kiro Crew refused to sign this process in: {reason}") from None
        except ValueError:
            raise _Refused("Kiro Crew answered the sign-in with something unreadable") from None
        except (OSError, http.client.HTTPException) as exc:
            raise _Refused(_lost(exc)) from None
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise _Refused("Kiro Crew answered the sign-in with no credential")
        return token

    def _bearer(self, *, fresh: bool) -> str:
        with self._lock:
            if fresh or not self._token:
                self._token = self._mint()
            return self._token

    def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float = REQUEST_TIMEOUT_SECS,
    ) -> Any:
        """Open one Crew API request as the owner, signing in again once on a ``401``."""
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._bearer(fresh=attempt > 0)}"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(
                f"http://{_CLI_LOOPBACK}:{self._port}{path}",
                data=data,
                headers=headers,
                method=method,
            )
            try:
                return self._open(req, _API_OPERATION, timeout)
            except urllib.error.HTTPError as exc:
                reason = _reason(exc)
                if exc.code != 401 or attempt > 0:
                    raise _Refused(reason) from None
                # Expired or revoked: nothing ran, so asking again is safe.
        raise AssertionError("unreachable")

    def _get_json(self, path: str) -> dict[str, Any]:
        with self._send("GET", path) as resp:
            try:
                data = json.loads(resp.read())
            except ValueError:
                raise _Refused("Kiro Crew answered with something unreadable") from None
            except (OSError, http.client.HTTPException) as exc:
                raise _Refused(_lost(exc)) from None
        return data if isinstance(data, dict) else {}

    def list_bots(self) -> str:
        rows: list[dict[str, Any]] = []
        query: dict[str, Any] = {"limit": 100}
        more = False
        for _page in range(_BOT_PAGES):
            page = self._get_json("/v1/crew/bots?" + urllib.parse.urlencode(query))
            rows += [row for row in page.get("data") or [] if isinstance(row, dict)]
            more = bool(page.get("has_more")) and bool(rows)
            if not more:
                break
            query["after"] = rows[-1].get("id")
        if not rows:
            return "This Kiro Crew has no Bots yet. Make one on the Bots page of the dashboard."
        lines = ["The person's Kiro Crew Bots (pass a name to ask_bot):"]
        for row in rows:
            line = f"- {row.get('id')} ({row.get('status') or 'idle'})"
            if row.get("description"):
                line += f": {row['description']}"
            lines.append(line)
        if more:
            lines.append(
                f"This shows the first {len(rows)} Bots, and there are more. ask_bot also "
                "takes the name of a Bot not shown here."
            )
        return "\n".join(lines)

    def ask_bot(self, bot: str, message: str, conversation: str = "") -> DeferredTool:
        body: dict[str, Any] = {"model": bot, "input": message, "stream": True}
        if conversation:
            body["conversation"] = conversation
        turn = _Turn(bot)
        thread = threading.Thread(
            target=turn.run,
            args=(
                lambda: self._send("POST", "/v1/responses", body, STREAM_TIMEOUT_SECS),
                self._keep,
                self.forget,
            ),
            name="mcp-serve-turn",
            daemon=True,
        )
        return _Reply(self, turn, thread)

    def get_reply(self, response_id: str) -> "str | DeferredTool":
        if not _RESPONSE_ID_RE.fullmatch(response_id):
            raise _Refused(
                "get_reply takes the response_id an ask_bot answer gave: resp_ and 32 hex digits"
            )
        with self._lock:
            turn = self._turns.get(response_id)
        if turn is not None:
            return _Reply(self, turn)
        response = self._get_json(f"/v1/responses/{urllib.parse.quote(response_id, safe='')}")
        ended = _Turn(str(response.get("model") or ""))
        ended.response_id = response_id
        conversation = response.get("conversation")
        if isinstance(conversation, dict):
            ended.conversation_id = str(conversation.get("id") or "")
        if response.get("status") in ("queued", "in_progress", "requires_action"):
            return _answer(
                ended,
                "This turn is still running, and this MCP server did not start it, so it "
                "cannot wait for it. Its reply shows in the Kiro Crew dashboard.",
            )
        ended.response = response
        return _ended(ended)

    def _keep(self, turn: _Turn) -> None:
        """Hold *turn*, which has started, for ``get_reply`` while its stream is open."""
        with self._lock:
            self._turns[turn.response_id] = turn

    def forget(self, turn: _Turn) -> None:
        """Drop *turn*: its stream has ended, so ``get_reply`` reads the gateway's record."""
        with self._lock:
            self._turns.pop(turn.response_id, None)

    def running(self, turn: _Turn) -> str:
        """The answer for *turn* when a call's wait ran out before it ended."""
        if turn.abandon_unstarted():
            return (
                f"Error: Kiro Crew did not start the Bot's turn within {int(WAIT_SECS)} "
                "seconds. If it starts later, it is stopped at once."
            )
        text = "The Bot is still working. Call get_reply with this response_id to wait again."
        if turn.conversation_id:
            # The public list (crew_api_public_approvals) filters on the turn's conv_
            # id. The owner list under /v1/crew/owner/approvals filters on the session
            # instead, and this server does not call it.
            query = urllib.parse.urlencode({"conversation": turn.conversation_id})
            try:
                page = self._get_json(f"/v1/crew/approvals?{query}")
            except _Refused:
                page = {}
            pending = page.get("data")
            tools = sorted(
                {str(row.get("tool") or "a tool") for row in pending or [] if isinstance(row, dict)}
            )
            if tools:
                # The first page names enough to send the person to the dashboard;
                # "other tools" says that it held more.
                named = ", ".join(tools) + (" and other tools" if page.get("has_more") else "")
                text += (
                    f" It is waiting for the person to approve {named} in the Kiro "
                    "Crew dashboard. Tell the person; only they can answer it."
                )
        return _answer(turn, text)

    def call(self, name: str, args: dict[str, Any]) -> "str | DeferredTool":
        try:
            if name == "list_bots":
                return self.list_bots()
            if name == "ask_bot":
                return self.ask_bot(args["bot"], args["message"], args.get("conversation", ""))
            if name == "get_reply":
                return self.get_reply(args["response_id"])
        except _Refused as exc:
            return f"Error: {exc}"
        return f"Error: unknown tool {name!r}"


def _validate(name: str, args: dict[str, Any]) -> dict[str, Any]:
    args = args or {}
    validate_mcp_tool_arguments(args, _SCHEMAS.get(name))
    return args


def inside_kiro_crew() -> bool:
    """Whether a Kiro Crew gateway started this process's tree."""
    return os.environ.get(constants.KIROCREW_SPAWNED_ENV) == constants.KIROCREW_SPAWNED_VALUE


def run_mcp_server() -> None:
    """Serve the tools over stdio until the client closes it: ``kirocrew mcp serve``."""
    list_tools: Callable[[], list[dict[str, Any]]]
    call_tool: Callable[[str, dict[str, Any]], "str | DeferredTool"]
    if inside_kiro_crew():
        print(
            "kirocrew mcp serve is for an MCP client outside Kiro Crew. Kiro Crew "
            "started this process, so it lists no tools.",
            file=sys.stderr,
        )

        def list_tools() -> list[dict[str, Any]]:
            return []

        def call_tool(_name: str, _raw_args: dict[str, Any]) -> "str | DeferredTool":
            return "Error: these tools serve an MCP client outside Kiro Crew"

    else:
        server = BotsServer(resolve_client_port(None))

        def list_tools() -> list[dict[str, Any]]:
            return [dict(tool) for tool in _TOOLS]

        def call_tool(name: str, raw_args: dict[str, Any]) -> "str | DeferredTool":
            return call_tool_with_logging(
                name,
                raw_args,
                _validate,
                server.call,
                session_key=f"mcp_{SERVER_NAME}",
                downstream_service=SERVER_NAME,
            )

    run_mcp_stdio_loop(
        SERVER_NAME,
        SERVER_VERSION,
        list_tools,
        call_tool,
        error_prefix_is_error=True,
        instructions=_INSTRUCTIONS,
    )
