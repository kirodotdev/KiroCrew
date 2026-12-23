"""The lease's own gateway as a client of the conversations its session host holds.

A runner chat's own Kiro Crew (:mod:`.session_crew`) runs turns on the chat, when a
session it opened reports back for instance. Its runtime reaches the host through the
same socket the tool bridges use (:mod:`.session_mcp`) and speaks plain ACP there:

* ``initialize`` and ``session/new``/``session/load``/``session/resume`` are answered from what the
  harness said when the conversation was opened: it joins, it never starts one.
* The model, the mode and other settings are the person's to choose on their own
  chat, so a request that sets one is answered and goes no further.
* ``session/prompt`` waits for a running turn to end, then runs like any client's.
* Everything the agent says is copied to it, as to every client. Between its own
  turns those are turns it did not start; it is told when each ends.
* A permission ask nobody else can answer goes to it, so its own approval rules
  (the chat's Trust, denied commands, hooks) decide with the person's computer off.
  It must be able to decide as that computer would (:meth:`LocalClients.decides`);
  otherwise the ask waits for the person.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_AGENT_STARTED_TURNS, backend_from_stored
from kiro_crew.agent_sdk.joined_session_rules import needs_rules
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.session_open_state import OPENING_METHODS, SETTING_METHODS

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost, _Session


class LocalClients:
    """The attached runtimes of the lease's own gateway, by client id."""

    def __init__(self, host: "SessionHost") -> None:
        self.host = host
        #: The conversation id each opened, which it goes on using when the person
        #: starts the chat's conversation over.
        self._opened_as: dict[str, str] = {}
        #: Those that read what the agent does between their own prompts. One still
        #: starting would turn an ask down.
        self._reading: set[str] = set()
        self._waking: set[str] = set()
        #: client id -> the running turn it joined midway (:class:`.LiveTurn`), whose
        #: beginning it is given before the first ask.
        self._joined: dict[str, int] = {}
        #: client id -> (the session it attached to, its writer)
        self.clients: dict[str, tuple[str, asyncio.StreamWriter]] = {}
        self._ids = itertools.count(1)

    def of(self, key: str) -> list[str]:
        return [client for client, (session, _w) in self.clients.items() if session == key]

    async def serve(
        self, key: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Carry one attached runtime until it ends."""
        session = self.host.sessions.get(key)
        if session is None:
            return
        client = f"r-{next(self._ids)}"
        self.clients[client] = (key, writer)
        try:
            while line := await reader.readline():
                with contextlib.suppress(ValueError, RecursionError):
                    msg = json.loads(line)
                    if isinstance(msg, dict):
                        await self._on_message(client, session, msg)
        finally:
            self.clients.pop(client, None)
            self._opened_as.pop(client, None)
            self._reading.discard(client)
            self._joined.pop(client, None)
            session.queue = [q for q in session.queue if q[0] != client]

    async def _on_message(self, client: str, session: "_Session", msg: dict[str, Any]) -> None:
        method, msg_id = msg.get("method"), msg.get("id")
        if method in OPENING_METHODS:
            asked = (msg.get("params") or {}).get("sessionId")
            self._opened_as[client] = str(asked or session.acp_session)
            if session.live.running:
                self._joined[client] = session.live.number
            await self._answer(client, msg_id, self._opened(session, method == "session/new"))
            return
        if method in SETTING_METHODS:
            options = (session.opened or {}).get("configOptions")
            await self._answer(client, msg_id, {"configOptions": options} if options else {})
            return
        if method == "session/cancel":
            # Its own turn only: a turn the person runs is theirs to stop.
            if session.turn is None or session.turn.client != client:
                return
        elif method not in (None, "initialize", "session/prompt"):
            if msg_id is not None:
                error = {"code": -32601, "message": f"{method} is the person's own client's"}
                await self._write(client, {"jsonrpc": "2.0", "id": msg_id, "error": error})
            return
        if method == "session/prompt":
            self._reading.add(client)
        params = msg.get("params")
        if isinstance(params, dict) and "sessionId" in params:
            msg = {**msg, "params": {**params, "sessionId": session.acp_session}}
        frame = {"type": "acp", "session": session.key, "msg": msg}
        try:
            await self.host._on_acp(client, self._member(session), frame)
        except (SandboxError, OSError) as exc:
            await self.host._refuse(client, frame, str(exc))

    @staticmethod
    def _member(session: "_Session") -> str:
        """Its turns belong to the person whose chat it is, so a tool of theirs answers."""
        return session.member

    @staticmethod
    def _opened(session: "_Session", new: bool) -> dict[str, Any]:
        opened = session.opened or {}
        return {"sessionId": session.acp_session, **opened} if new else opened

    # -- what the host sends ------------------------------------------------------------
    async def took(self, frame: dict[str, Any]) -> bool:
        """Deliver ``frame`` to the runtimes it is for; True when it is for one alone."""
        target, msg = frame.get("to"), frame.get("msg")
        if isinstance(target, str) and target in self.clients:
            if isinstance(msg, dict):
                await self._write(target, msg)
            return True
        if target is None and isinstance(msg, dict):
            for client in self.of(str(frame.get("session") or "")):
                await self._write(client, msg)
        return False

    async def offer_ask(self, session: "_Session", msg: dict[str, Any]) -> None:
        """Give an ask nobody else can answer to the lease's gateway, attaching it if needed."""
        if not self.decides(session):
            return
        reading = [c for c in self.of(session.key) if c in self._reading]
        if reading:
            await self._give_ask(reading[0], session, msg)
            return
        # In the background: the harness's own output must be read on meanwhile.
        if session.key not in self._waking:
            self._waking.add(session.key)
            self.host.keep(self._wake(session))

    @staticmethod
    def decides(session: "_Session") -> bool:
        """Whether the lease's gateway can decide an ask as the person's computer would.

        A Kiro engine asks under limits only Kiro Crew enforces and never sends them
        on, and DeepSeek asks because Kiro Crew's gate has it ask, so their chats say
        what decides (``contract.CREW_RULES``). A computer that says none leaves the
        asks waiting: it is an older one, or it has rules of the person's own that the
        lease does not hold.
        """
        if session.about is None:
            return False
        if needs_rules(session.harness):
            return isinstance(session.about.get(contract.CREW_RULES), dict) and session.live.whole
        return reads_unprompted_turns(session.harness)

    async def _give_ask(self, client: str, session: "_Session", ask: dict[str, Any]) -> None:
        """Send ``ask``, after what ``client`` missed of the turn that asks it."""
        if needs_rules(session.harness) and (self._joined.pop(client, None) == session.live.number):
            for frame in session.live.frames():
                await self._write(client, frame)
        await self._write(client, ask)

    async def _wake(self, session: "_Session") -> None:
        """Have the gateway attach, then give it every ask that still has nobody."""
        try:
            await self.host._adopt(session, wake=True)
        finally:
            self._waking.discard(session.key)
        attached = self.of(session.key)
        self._reading.update(attached)
        if attached:
            await self._hand_asks(attached[0], session)

    async def _hand_asks(self, client: str, session: "_Session") -> None:
        turn = session.turn
        if turn is None or turn.client in self.host.clients:
            return
        if any(member == turn.member for member in self.host.clients.values()):
            return
        for ask in list(session.asks.values()):
            await self._give_ask(client, session, ask)

    async def _answer(self, client: str, msg_id: Any, result: Any) -> None:
        await self._write(client, {"jsonrpc": "2.0", "id": msg_id, "result": result})

    async def _write(self, client: str, msg: dict[str, Any]) -> None:
        entry = self.clients.get(client)
        if entry is None:
            return
        params, known = msg.get("params"), self._opened_as.get(client)
        if known and isinstance(params, dict) and "sessionId" in params:
            msg = {**msg, "params": {**params, "sessionId": known}}
        with contextlib.suppress(ConnectionError, RuntimeError):
            entry[1].write(json.dumps({"jsonrpc": "2.0", **msg}).encode("utf-8") + b"\n")
            await entry[1].drain()


def reads_unprompted_turns(harness: str) -> bool:
    """Whether any runtime of ``harness`` takes up a turn it did not start."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

    backend = backend_from_stored(harness)
    return backend == ACP_BACKEND_CLAUDE and backend in ACP_BACKENDS_AGENT_STARTED_TURNS


def turn_ended_note(acp_session: str, usage: dict[str, Any]) -> dict[str, Any]:
    """What tells a client that did not prompt that the turn it is reading ended.

    The frame Claude Code itself closes such a turn with
    (``acp.client_transport._ends_agent_started_turn``).
    """
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": acp_session,
            "update": {
                **usage,
                "sessionUpdate": "usage_update",
                "_meta": {"_claude/origin": {"kind": "coordinator"}},
            },
        },
    }


__all__ = ["LocalClients", "reads_unprompted_turns", "turn_ended_note"]
