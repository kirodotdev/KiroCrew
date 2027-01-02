"""The edition's message gate, asked before a Slack channel server's event starts a turn.

``SlackEnterpriseGate.intercept_message`` decides whether inbound Slack input may reach the
agent. The built-in Slack asks it for every message and for each other entry point that
starts a turn (:func:`kiro_crew.slack.message_gate.turn_admitted`); ``boot.prepare`` asks it
here, through the same function, for every event a Slack channel server hands a Bot: a
message, a button press, a reaction. A Stop press starts no turn and never asks.

It is asked after the event passed the ``channels`` policy and the Bot's own lists, and
before its first side effect. An event it refuses is taken off the queue and starts no turn,
so the person writes again once the gate lets them in. Each event is asked about once for
the same facts: a message held while the Bot is busy is judged when it came, as a message the
built-in Slack queues is, and one refused gets one answer however often the host looks at it
again. A change in one of those facts is asked about: after a restart no sender is proven.

The gate answers the person through the ``slack`` of the orchestrator it is handed. That is
the built-in connection, another app, which may not be in the conversation or not exist. So
it is handed the same orchestrator with the Bot's own connection in that place
(:class:`_BotSlack`), which can write one private line and nothing else.

The built-in Slack asks the gate only about a person the owner allowed, and, unless a
channel is set to answer everything, only when the Bot was spoken to. A Bot may hear
everyone in a channel (``*``) and hears each message there. So the gate is also handed
``channel_event`` (:class:`ChannelEvent`), which says both, for it to choose whom it
answers and when.

The public default answers ``PROCESS`` to everything, so nothing here refuses or posts.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.channel_host.settings import is_direct_message
from kiro_crew.sel import sel
from kiro_crew.slack.message_gate import turn_admitted

#: The ``channels`` member the gate judges: the seam is the Slack one.
MEMBER = "slack"
#: ``boot.prepare``'s answer for an event the gate refused. Unlike ``DROPPED``, it is about
#: one sender, so it never holds another person's message in the same conversation.
REFUSED = "refused"
#: The Slack server's tool that writes the line (``kirocrew_channel_slack.private_line``).
LINE_TOOL = "post_private_line"
#: Events whose answer is remembered; an older one is asked about again.
MAX_ANSWERS = 2000

#: ``(server, tool, arguments)`` to that server's answer: ``ChannelHost.ui_call``.
UiCall = Callable[[str, str, dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class ChannelEvent:
    """What a gate needs to know before it answers the sender of a channel server's event."""

    #: The Crew's owner is proven to have written it (``deliver.owner_message``, on an
    #: entry that talks to real Slack). A gate that answers with something of the
    #: owner's (a sign-in link) sends it to nobody else. False also covers what cannot
    #: be proven: a Crew that was never told the owner's Slack id, or a message that
    #: waited over a restart. So a line to anyone else also says what the owner does
    #: next: write again, or fill in the id on the Bot's Slack card.
    by_owner: bool
    #: A direct message or an @mention of the Bot. Any other message is one the Bot only
    #: overheard, and a reaction or a button press says nothing to it, so a line about
    #: one would surprise its sender.
    addressed: bool


class _BotSlack:
    """The two Slack calls a gate answers a person with, over the Bot's own app.

    Named and called as ``SlackClientOps`` has them, for text alone. A line goes into the
    thread the person wrote in unless the gate names one. Each call opens a connection of
    its own, so a gate may make it from an event loop of its own. It does not hold up its
    answer for it: with Slack over the relay, the gateway itself carries the line.
    """

    def __init__(self, call: Callable[[dict[str, Any]], Awaitable[Any]], thread: str) -> None:
        self._call = call
        self._thread = thread

    async def post_message(self, channel: str, text: str, thread_ts: str | None = None) -> None:
        """A line in a one-to-one direct message; the server refuses any other place."""
        thread = thread_ts or self._thread
        await self._call({"conversation": channel, "text": text, "thread_id": thread})

    async def post_ephemeral(
        self, channel: str, user_id: str, text: str, *, thread_ts: str | None = None
    ) -> None:
        """A line in *channel* only *user_id* sees."""
        thread = thread_ts or self._thread
        await self._call(
            {"conversation": channel, "user": user_id, "text": text, "thread_id": thread}
        )


class _OverBot:
    """The orchestrator as the gate sees it for an event a channel server brought."""

    def __init__(self, orch: Any, slack: _BotSlack, event: ChannelEvent) -> None:
        self._orch = orch
        self.slack = slack
        self.channel_event = event

    def __getattr__(self, name: str) -> Any:
        return getattr(self._orch, name)


class MessageGate:
    """Asks the edition's gate about each Slack event once."""

    def __init__(self, orch: Any, ui_call: UiCall) -> None:
        self._orch = orch
        self._ui_call = ui_call
        #: The answer for each event and the facts it was judged by, under a digest of
        #: both: an event's id is the server's own text, of any length.
        self._answers: OrderedDict[bytes, bool] = OrderedDict()

    def admits(
        self, server: str, bot: str, member: str, event: dict[str, Any], *, by_owner: bool
    ) -> bool:
        """Whether *event*, which *server* of chat app *member* handed *bot*, may start a turn.

        Runs on the gateway's loop, with no wait. A gate that raises refuses
        (``turn_admitted``).
        """
        if member != MEMBER:
            return True
        data = event["data"]
        conversation = str(data.get("conversation_id") or "")
        sender = str(data.get("user_id") or "")
        addressed = data.get("kind") == "message" and (
            is_direct_message(conversation, member) or data.get("is_mention") == "true"
        )
        event_id = str(event.get("eventId") or "")
        judged = [server, bot, event_id, conversation, sender, by_owner, addressed]
        key = hashlib.sha256(json.dumps(judged).encode()).digest()
        if event_id and key in self._answers:
            return self._answers[key]
        # No thread is named to the gate: the turn runs in the Bot's own chat, and a gate
        # may tie the thread it is given to a session of its own.
        admitted = turn_admitted(
            _OverBot(
                self._orch,
                _BotSlack(
                    lambda args: self._post(server, sender, args),
                    str(data.get("thread_id") or ""),
                ),
                ChannelEvent(by_owner=by_owner, addressed=addressed),
            ),
            channel=conversation,
            sender_id=sender,
            thread_ts=None,
            entry="channel_server",
        )
        if event_id:
            self._answers[key] = admitted
            if len(self._answers) > MAX_ANSWERS:
                self._answers.popitem(last=False)
        return admitted

    async def _post(self, server: str, sender: str, args: dict[str, Any]) -> None:
        """Write the gate's line to *sender* through *server*, and audit how it went.

        The row names the conversation, never the line, which may hold a sign-in link."""
        error = "cancelled"
        try:
            await self._ui_call(server, LINE_TOOL, args)
            error = ""
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            sel().log_api_access(
                caller=sender,
                operation="slack.message.private_line",
                outcome="error" if error else "ok",
                source="slack",
                resources=f"{server} {args['conversation']}",
                error=error,
            )
