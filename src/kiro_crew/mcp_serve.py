"""``kirocrew mcp serve``: the person's Bots as tools of an MCP client outside Kiro Crew.

An MCP client such as Kiro CLI or Claude Code starts this command from its own MCP
config and talks MCP to it over stdio. Each tool is a call to the running gateway's
Crew API, made with a local grant the owner approves for the Bots named with ``--bot``
(:mod:`kiro_crew.mcp_serve_grant`):

* ``list_bots`` reads ``GET /v1/crew/bots``: the grant's Bots.
* ``ask_bot`` runs one turn with ``POST /v1/responses`` (``model`` is the Bot's name,
  ``stream`` on) and waits up to :data:`WAIT_SECS` for the reply.
* ``get_reply`` waits again for a turn ``ask_bot`` left running, or reads a turn that
  ended with ``GET /v1/responses/{response_id}``.

The first call asks the owner for the grant, and its answer names the
``kirocrew grants approve`` command and the code the owner types. A later call waits up
to :data:`WAIT_SECS` for the owner's answer. The command opens no listener and adds no
route or credential kind. A tool approval the Bot's turn raises is answered in the
dashboard; no tool here answers one.

A process that a Kiro Crew gateway started (``KIROCREW_SPAWNED``: an agent session's
MCP server, a pooled backend, an app backend) lists no tools. The Kiro global
``~/.kiro/settings/mcp.json``, where a Kiro CLI user adds this server, is merged into
Kiro Crew's own agent too, and a Bot there must not ask for a grant or run turns
through this server.

``POST /v1/responses`` stops a turn whose caller has closed the connection, so a
thread starts each turn at the call's first step and holds its stream, with a read
deadline longer than any turn may run (:data:`STREAM_TIMEOUT_SECS`), and the turn stops
when the process ends. One process serves one client over stdio, so the grant and the
turns it holds are that client's own, and it holds a turn only while its stream is open.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Final, Iterator, Sequence

from kiro_crew import constants
from kiro_crew.cli_server_peer import _CLI_LOOPBACK
from kiro_crew.config.sections_limits import CHAT_TURN_TIMEOUT_MAX
from kiro_crew.mcp_page_fit import fit_page_reply
from kiro_crew.mcp_serve_grant import LocalGrant
from kiro_crew.mcp_serve_grant import Refused as _Refused
from kiro_crew.mcp_serve_grant import Waiting
from kiro_crew.mcp_serve_grant import lost as _lost
from kiro_crew.mcp_serve_grant import open_on_gateway, read_refusal
from kiro_crew.mcp_shared import DeferredTool, call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.port_resolution import resolve_client_port
from kiro_crew.validation import MAX_RESPONSE_LEN, validate_mcp_tool_arguments

SERVER_NAME: Final = "kirocrew"
SERVER_VERSION: Final = "1.0.0"

#: How long one ``ask_bot`` or ``get_reply`` call waits for the reply before it answers
#: that the Bot is still working: under the 120 s many MCP clients give one call.
WAIT_SECS: Final = 90.0
#: The least a call waits for its turn when the owner approves the grant near the end
#: of the call's wait: time for the gateway to start the turn and give its ids, and the
#: call still answers within the client's 120 s.
LATE_GRANT_SECS: Final = 10.0
#: How often a waiting call looks at its turn again.
POLL_SECS: Final = 0.5
#: The socket timeout of a request the gateway answers at once.
REQUEST_TIMEOUT_SECS: Final = 60.0
#: The socket timeout of a turn's stream: longer than any turn may run. The gateway
#: sends nothing while a Bot makes tool calls without reply text, and ends every turn
#: by ``agent.chat_turn_timeout_secs``, which is at most ``CHAT_TURN_TIMEOUT_MAX``.
STREAM_TIMEOUT_SECS: Final = CHAT_TURN_TIMEOUT_MAX + REQUEST_TIMEOUT_SECS
#: The most pages ``list_bots`` reads, and the Bots it asks ``GET /v1/crew/bots`` for on each.
_BOT_PAGES: Final = 10
_BOT_PAGE_SIZE: Final = 100
#: The longest status and description of a Bot that ``list_bots`` keeps; a longer one
#: is cut and ends in "…". A Bot's name is kept whole: ``ask_bot`` takes it as written,
#: and the gateway names no Bot longer than ``constants.MAX_SHORT_STRING`` characters.
_STATUS_CHARS: Final = 20
_DESCRIPTION_CHARS: Final = 200
#: The shape of an id the gateway gives a response, as ``_ID_RE`` in
#: ``dashboard.crew_api_response_records`` defines it. It is copied here so this CLI
#: module imports no dashboard code. ``get_reply`` sends no other id, because one with
#: a ``/`` or ``..`` in it could name another Crew API route.
_RESPONSE_ID_RE: Final = re.compile(r"resp_[0-9a-f]{32}")
#: The gateway runs a grant's ``POST /v1/responses`` turn in a session named ``resp-g-``
#: and the hex of its ``resp_`` id (``crew_api_app_turn.GRANT_SLOT_PREFIX``). The
#: dashboard's Sessions list shows it while it runs, and Older Sessions once it has ended.
_SESSION_PREFIX: Final = "resp-g-"
#: The audit operation of the peer proof.
_API_OPERATION: Final = "mcp_serve_crew_api"
_TERMINAL_EVENTS: Final = frozenset(
    {"response.completed", "response.failed", "response.incomplete"}
)
_NO_BOT: Final = (
    "Error: this server names no Bot to ask. Add --bot and a Bot's name to its command in "
    "the MCP client's config, once for each Bot, for example kirocrew mcp serve --bot "
    "research. Then restart the client."
)

_INSTRUCTIONS: Final = (
    "These tools reach the person's Kiro Crew Bots that the owner approved for this "
    "server. When a tool answers that the owner has not approved it yet, show the person "
    "the command and the code it gives, and call the tool again once they ran it. Call "
    "list_bots for the Bots' names, then ask_bot to send one a message. When ask_bot "
    "says the Bot is still working, call get_reply with the response_id it gave. A Bot "
    "may wait for the person to approve a tool in the Kiro Crew dashboard: tell the "
    "person, and never try to approve it yourself."
)

_TOOLS: Final[list[dict[str, Any]]] = [
    {
        "name": "list_bots",
        "description": (
            "List the Kiro Crew Bots this server may ask: each Bot's name, what it is "
            "for, and whether it is busy. Pass a name to ask_bot."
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
                    "maxLength": constants.MAX_SHORT_STRING,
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


def _clipped(value: Any, limit: int) -> str:
    """*value* as text of at most *limit* characters; a longer one ends in "…"."""
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


class _Reply(DeferredTool):
    """A call waiting for *turn* to end, until *deadline*: :data:`WAIT_SECS` from now
    unless the call already waited for the grant.

    An ``ask_bot`` call starts its turn's *thread* at its first step. The stdio loop
    steps a call only once it has parked it, so a call the loop turns away before that
    step (a full parked-call table) has sent nothing, and the loop's answer to try
    again holds. :meth:`abandon` answers a call the loop gives up on after it.
    """

    phase = "waiting_for_bot"

    def __init__(
        self,
        server: "BotsServer",
        turn: _Turn,
        thread: threading.Thread | None = None,
        deadline: float | None = None,
    ) -> None:
        self._server = server
        self._turn = turn
        self._thread = thread
        #: Set by the step that starts *thread*: from then on the gateway may have the turn.
        self._sent = False
        self._lock = threading.Lock()
        self._deadline = time.monotonic() + WAIT_SECS if deadline is None else deadline
        self._next = time.monotonic()

    def cancel(self) -> None:
        """Stop the turn if it has not started: the gateway may still be starting it."""
        self._turn.abandon_unstarted()

    def abandon(self) -> str | None:
        """Answer the call when the loop gives up on it without stepping it again.

        ``None``, the loop's "retry the call", only while this call has sent nothing;
        its turn is then never sent. Once it has, a retry would send the message
        again, so the answer is the turn's own end, or its ids and that it did not
        finish.
        """
        with self._lock:
            if not self._sent:
                self._thread = None
                return None
        if self._turn.done.is_set():
            return _ended(self._turn)
        if self._turn.abandon_unstarted():
            return _answer(
                self._turn,
                "Error: this server stopped waiting before Kiro Crew started the Bot's "
                "turn. If it starts later, it is stopped at once. Check the dashboard "
                "before you send the message again.",
                error=True,
            )
        return _answer(
            self._turn,
            "Error: this server stopped waiting before the Bot's turn finished. A retry "
            "would send the message again, so check the turn in the Kiro Crew dashboard "
            "first.",
            error=True,
        )

    def due_at(self) -> float:
        return min(self._next, self._deadline)

    def step(self) -> str | None:
        with self._lock:
            if self._thread is not None:
                self._thread.start()
                self._thread = None
                self._sent = True
        if self._turn.done.is_set():
            return _ended(self._turn)
        if time.monotonic() >= self._deadline:
            return self._server.running(self._turn)
        self._next = time.monotonic() + POLL_SECS
        return None


class _Approval(DeferredTool):
    """A call made before the owner approved this server's grant.

    The call that sends the grant request answers at once with how the owner approves
    it. A later call waits up to :data:`WAIT_SECS` for the owner's answer, then runs its
    tool, or answers the same again. It sends a Bot nothing before its tool runs, so
    until then the loop's "retry the call" holds; after it, the tool's own call answers
    for it.
    """

    phase = "waiting_for_owner"

    def __init__(self, server: "BotsServer", name: str, args: dict[str, Any]) -> None:
        self._server = server
        self._name = name
        self._args = args
        #: The tool's own call, once the grant came and it returned one.
        self._then: DeferredTool | None = None
        self._abandoned = False
        self._lock = threading.Lock()
        self._deadline = time.monotonic() + WAIT_SECS
        self._next = time.monotonic()

    def due_at(self) -> float:
        if self._then is not None:
            return self._then.due_at()
        return min(self._next, self._deadline)

    def progress_phase(self) -> str:
        return self._then.progress_phase() if self._then is not None else self.phase

    def cancel(self) -> None:
        if self._then is not None:
            self._then.cancel()

    def abandon(self) -> str | None:
        with self._lock:
            then = self._then
            if then is None:
                self._abandoned = True
                return None
        return then.abandon()

    def step(self) -> str | None:
        if self._then is not None:
            return self._then.step()
        try:
            self._server._grant.bearer()
        except Waiting as exc:
            if exc.asked_now or time.monotonic() >= self._deadline:
                return f"Error: {exc}"
            self._next = time.monotonic() + POLL_SECS
            return None
        except _Refused as exc:
            return f"Error: {exc}"
        # One call has one wait: its tool waits for what is left of it, and at least
        # LATE_GRANT_SECS, so the client still hears from the call within its 120 s.
        deadline = max(self._deadline, time.monotonic() + LATE_GRANT_SECS)
        result = self._server.run(self._name, self._args, deadline)
        if not isinstance(result, DeferredTool):
            return result
        with self._lock:
            if self._abandoned:
                # The loop answered this call already and steps it no more.
                return None
            self._then = result
        return result.step()


class BotsServer:
    """The tools of one ``kirocrew mcp serve`` process, for the one client it serves."""

    def __init__(self, port: int, bots: Sequence[str] = ()) -> None:
        self._port = port
        self._bots = tuple(bots)
        self._grant = LocalGrant(port, self._bots)
        self._lock = threading.Lock()
        #: The running turns this process started, by response id. ``get_reply`` reads
        #: an ended turn back from the gateway's record, which does not keep a reply
        #: over ``MAX_REPLY_BYTES`` (1 MiB): that reply shows only in the dashboard.
        self._turns: dict[str, _Turn] = {}

    def close(self) -> None:
        """Give the grant up: the client closed this server."""
        self._grant.revoke()

    def _send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        timeout: float = REQUEST_TIMEOUT_SECS,
    ) -> Any:
        """Open one Crew API request with the grant, refreshed once on a ``401``
        ``invalid_token``: the access token ended on the way, and nothing ran."""
        data = None if body is None else json.dumps(body).encode()
        token = self._grant.bearer()
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {token}"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(
                f"http://{_CLI_LOOPBACK}:{self._port}{path}",
                data=data,
                headers=headers,
                method=method,
            )
            try:
                return open_on_gateway(req, self._port, timeout, _API_OPERATION)
            except urllib.error.HTTPError as exc:
                code, reason = read_refusal(exc)
                if exc.code == 401 and code == "invalid_token" and attempt == 0:
                    token = self._grant.refreshed(token)
                    continue
                if code == "model_not_found":
                    reason = (
                        f"{reason.rstrip('.')}. This server can ask only the Bots its grant "
                        "holds: list_bots names them."
                    )
                raise _Refused(reason) from None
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
        # Each Bot's name, status and description, each bounded where it is kept.
        rows: list[tuple[str, str, str]] = []
        query: dict[str, Any] = {"limit": _BOT_PAGE_SIZE}
        more = False
        for _page in range(_BOT_PAGES):
            page = self._get_json("/v1/crew/bots?" + urllib.parse.urlencode(query))
            data = [row for row in page.get("data") or [] if isinstance(row, dict)]
            rows += [
                (
                    str(row.get("id")),
                    _clipped(row.get("status") or "idle", _STATUS_CHARS),
                    _clipped(row.get("description"), _DESCRIPTION_CHARS),
                )
                for row in data[:_BOT_PAGE_SIZE]
            ]
            more = bool(page.get("has_more")) and bool(rows)
            if not more:
                break
            query["after"] = rows[-1][0]
        if not rows:
            return (
                "The owner gave this server's grant no Bot. Restart the MCP client to ask "
                "again, and approve it with --bot for each Bot."
            )

        def render(page: dict[str, Any]) -> str:
            shown = page["entries"]
            lines = ["The Kiro Crew Bots this server may ask (pass a name to ask_bot):"]
            for name, status, description in shown:
                lines.append(f"- {name} ({status})" + (f": {description}" if description else ""))
            left_out = len(rows) - len(shown)
            if left_out or more:
                note = f"This shows the first {len(shown)} Bots"
                if left_out:
                    note += (
                        f". {left_out} more were left out to keep this answer under "
                        f"{MAX_RESPONSE_LEN:,} characters"
                    )
                if more:
                    note += ", and there are more"
                lines.append(f"{note}. ask_bot also takes the name of a Bot not shown here.")
            return "\n".join(lines)

        # Past the tool-reply cut, whole rows are left out and counted, so no name is cut.
        page = {"entries": rows, "has_more": more, "next_offset": len(rows)}
        return fit_page_reply(page, 0, render)

    def ask_bot(
        self, bot: str, message: str, conversation: str = "", deadline: float | None = None
    ) -> DeferredTool:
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
        return _Reply(self, turn, thread, deadline)

    def get_reply(self, response_id: str, deadline: float | None = None) -> "str | DeferredTool":
        if not _RESPONSE_ID_RE.fullmatch(response_id):
            raise _Refused(
                "get_reply takes the response_id an ask_bot answer gave: resp_ and 32 hex digits"
            )
        with self._lock:
            turn = self._turns.get(response_id)
        if turn is not None:
            return _Reply(self, turn, deadline=deadline)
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
        text = (
            "The Bot is still working, and it may be waiting for an approval in the "
            "Kiro Crew dashboard. Call get_reply with this response_id to wait again."
        )
        return _answer(turn, text)

    def call(self, name: str, args: dict[str, Any]) -> "str | DeferredTool":
        if name not in _SCHEMAS:
            return f"Error: unknown tool {name!r}"
        if not self._bots:
            return _NO_BOT
        if not self._grant.granted:
            return _Approval(self, name, args)
        return self.run(name, args)

    def run(
        self, name: str, args: dict[str, Any], deadline: float | None = None
    ) -> "str | DeferredTool":
        """Run the tool *name*: the grant has come. A call that waited for it passes the
        *deadline* its reply wait ends at."""
        try:
            if name == "list_bots":
                return self.list_bots()
            if name == "ask_bot":
                return self.ask_bot(
                    args["bot"], args["message"], args.get("conversation", ""), deadline
                )
            return self.get_reply(args["response_id"], deadline)
        except _Refused as exc:
            return f"Error: {exc}"


def _validate(name: str, args: dict[str, Any]) -> dict[str, Any]:
    args = args or {}
    validate_mcp_tool_arguments(args, _SCHEMAS.get(name))
    return args


@contextlib.contextmanager
def _signals_held() -> Iterator[None]:
    """Ignore SIGINT and SIGTERM inside the block. Only the main thread can set them."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    held = (signal.SIGINT, signal.SIGTERM)
    prior = {sig: signal.signal(sig, signal.SIG_IGN) for sig in held}
    try:
        yield
    finally:
        for sig, handler in prior.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)


def inside_kiro_crew() -> bool:
    """Whether a Kiro Crew gateway started this process's tree."""
    return os.environ.get(constants.KIROCREW_SPAWNED_ENV) == constants.KIROCREW_SPAWNED_VALUE


def run_mcp_server(bots: Sequence[str] = ()) -> None:
    """Serve the tools over stdio until the client closes it: ``kirocrew mcp serve``.

    *bots* are the names given with ``--bot``: the Bots the grant asks for.
    """
    list_tools: Callable[[], list[dict[str, Any]]]
    call_tool: Callable[[str, dict[str, Any]], "str | DeferredTool"]
    server: BotsServer | None = None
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
        bots_server = server = BotsServer(resolve_client_port(None), bots)

        def list_tools() -> list[dict[str, Any]]:
            return [dict(tool) for tool in _TOOLS]

        def call_tool(name: str, raw_args: dict[str, Any]) -> "str | DeferredTool":
            return call_tool_with_logging(
                name,
                raw_args,
                _validate,
                bots_server.call,
                session_key=f"mcp_{SERVER_NAME}",
                downstream_service=SERVER_NAME,
            )

    try:
        run_mcp_stdio_loop(
            SERVER_NAME,
            SERVER_VERSION,
            list_tools,
            call_tool,
            error_prefix_is_error=True,
            instructions=_INSTRUCTIONS,
            # SIGINT and SIGTERM end the loop with a hard exit that skips this finally.
            signal_cleanup=None if server is None else server.close,
        )
    finally:
        if server is not None:
            # The loop has put the earlier SIGINT and SIGTERM handlers back, and either
            # signal would now end the process before the bounded revoke is done.
            with _signals_held():
                server.close()
