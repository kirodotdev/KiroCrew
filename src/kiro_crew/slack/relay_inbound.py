"""Slack events that reach this Crew over the Kiro relay (``slack.transport: relay``).

In relay mode the Crew opens no Socket Mode connection and holds no Slack token.
The relay's shared Slack app checks Slack's signature, finds the Crew a channel is
bound to, and sends the event down this Crew's host connection as a service request
for the ``slack`` source (``relay_client.services``). This module is that source's
handler: the Slack door.

The door takes exactly one path, ``POST /slack/events``, whose body is either a
Slack Events API envelope (``type: event_callback``) or a button click's
``block_actions`` payload, as Slack sent it. It checks that the caller the relay
named (``svc:slack:<team>:<channel>``) is the team and channel the body names,
answers 2xx at once and routes the envelope after, through the same
:func:`~kiro_crew.slack.events.dispatch_envelope` the Socket Mode listener calls.
So who may drive the Crew is decided as in socket mode: the owner and
``slack.shared_access`` users, with every channel rule unchanged.

The relay waits about 2 seconds for the answer, and asks Slack to send an event
again on a 503: the door answers 503 while the Crew cannot take an event yet (no
Slack client, or an update restart holds new work).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.messaging.dispatch import admit_inbound_callback
from kiro_crew.relay_client.services import (
    ServiceRequest,
    register_service_handler,
    unregister_service_handler,
)

if TYPE_CHECKING:
    from kiro_crew.slack.events_inbound import SeenCache
    from kiro_crew.slack.gateway import GatewayOrchestrator

logger = logging.getLogger(__name__)

#: The service source the relay names Slack's requests with.
SLACK_SOURCE = "slack"
#: The one path the relay's Slack door sends to.
SLACK_EVENTS_PATH = "/slack/events"
#: The connect error when relay mode has no client to answer Slack with.
RELAY_NO_CLIENT = "no Slack client for relay mode"


def relay_door_ready(orch: Any) -> bool:
    """Whether relay mode is taking Slack events: a door registered and a client to answer."""
    return getattr(orch, "_slack_relay_door", None) is not None and orch.slack is not None


def _kind_and_route(body: Any) -> Optional[tuple[str, str, str]]:
    """``(kind, team, channel)`` for a body the relay carries, else ``None``.

    The same fields the relay's delivery table reads: an event's outer
    ``team_id`` and ``event.channel``; a click's ``team.id`` and ``channel.id``.
    """
    if not isinstance(body, dict):
        return None
    if body.get("type") == "event_callback":
        event = body.get("event")
        team, channel = body.get("team_id"), (
            event.get("channel") if isinstance(event, dict) else None
        )
        kind = "events_api"
    elif body.get("type") == "block_actions":
        team_obj, channel_obj = body.get("team"), body.get("channel")
        team = team_obj.get("id") if isinstance(team_obj, dict) else None
        channel = channel_obj.get("id") if isinstance(channel_obj, dict) else None
        kind = "interactive"
    else:
        return None
    if not (isinstance(team, str) and team and isinstance(channel, str) and channel):
        return None
    return kind, team, channel


def _repeated_click(payload: dict) -> bool:
    """Whether this relayed click was taken already (marks it taken otherwise)."""
    from kiro_crew.slack.repeat_clicks import click_seen_before

    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions or not isinstance(actions[0], dict):
        return False
    if click_seen_before(payload, actions[0]):
        logger.info("dropped a repeated relayed Slack click (%s)", actions[0].get("action_id"))
        return True
    return False


class SlackRelayDoor:
    """The ``slack`` source's handler for one gateway."""

    def __init__(self, orch: GatewayOrchestrator, seen: SeenCache) -> None:
        self._orch = orch
        self._seen = seen

    async def __call__(self, request: ServiceRequest) -> int:
        if request.method != "POST" or request.path != SLACK_EVENTS_PATH:
            return 404
        try:
            body = json.loads(request.body)
        except (ValueError, UnicodeDecodeError):
            return 400
        route = _kind_and_route(body)
        if route is None:
            return 400
        kind, team, channel = route
        if request.user != f"svc:slack:{team}:{channel}":
            # The relay names the caller from the same body; a mismatch is not
            # a frame the relay's door built.
            logger.warning("refused a relayed Slack event whose caller names another channel")
            return 400
        orch = self._orch
        if orch.slack is None:
            return 503
        admitted: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self._route(kind, body, admitted), name="slack-relay-event")
        orch._handler_tasks.add(task)
        task.add_done_callback(orch._handler_tasks.discard)
        # Admission is the one step that may refuse; routing runs after the answer.
        return 200 if await admitted else 503

    async def _route(self, kind: str, payload: dict, admitted: asyncio.Future[bool]) -> None:
        from kiro_crew.slack.events import dispatch_envelope

        orch = self._orch
        try:
            # Reserved in this task, as the socket listener reserves in its own, so
            # the restart census counts the routing until it ends.
            ok = orch.sessions is None or await admit_inbound_callback(
                orch.sessions, channel_type="slack", route=None, human_input=False
            )
        except BaseException:
            admitted.set_result(False)
            raise
        admitted.set_result(ok)
        if not ok:
            logger.info("relayed slack envelope refused during update restart")
            return
        if kind == "interactive" and _repeated_click(payload):
            # The relay has Slack send a click again when the Crew's answer came
            # late; it was taken the first time. Marked only once admitted, so a
            # refused click stays retryable. Relay path only: socket mode keeps
            # its own handling unchanged.
            return
        await dispatch_envelope(orch, self._seen, kind, payload)


async def init_relay_mode(orch: GatewayOrchestrator, seen: SeenCache) -> None:
    """The relay transport's start-up: the shared Slack set-up, and no socket.

    The door is registered by :func:`connect_relay_door`, where socket mode connects.
    """
    from kiro_crew.messaging.queue_drain import register_drain
    from kiro_crew.slack import events
    from kiro_crew.slack.events_queue import _CHANNEL, _drain_slack_queue
    from kiro_crew.slack.shared_access import install as install_shared_access

    if not orch._slack_enabled:
        return
    if not await events.prepare_slack(orch):
        return
    if orch._bot_token:
        # As init_socket_mode does: slack.shared_access checks each listed id with
        # this client (users.info), and code channels probe the install with it.
        web_client = events.AsyncWebClient(token=orch._bot_token)
        install_shared_access(web_client)
        events._wire_slack_code_capability_probe(orch, web_client)
    orch._slack_relay_door = SlackRelayDoor(orch, seen)
    register_drain(_CHANNEL, lambda session_key: _drain_slack_queue(orch, session_key))


def connect_relay_door(orch: GatewayOrchestrator, permitted: bool) -> bool:
    """Start taking relayed Slack events; ``False`` when there is nothing to start.

    *permitted* is the ``channels`` governance answer for ``slack``, the same gate
    the socket connect passes; a deny drops the door so nothing registers it later.
    """
    door = getattr(orch, "_slack_relay_door", None)
    if door is None:
        return False
    if not permitted:
        logger.info("slack relay door not started: denied by channels governance policy")
        orch._slack_relay_door = None
        return False
    if orch.slack is None:
        # A door with no client could only answer 503, losing every event once
        # Slack stops sending it again; it is not opened, and status says why.
        logger.error("slack relay door not started: no Slack Web API client")
        orch._slack_connect_error = RELAY_NO_CLIENT
        orch._slack_relay_door = None
        return False
    register_service_handler(SLACK_SOURCE, door)
    print("👻 Kiro Crew gateway takes Slack events from the Kiro relay")
    return True


def close_relay_door(orch: GatewayOrchestrator) -> None:
    """Stop taking relayed Slack events (gateway stop)."""
    door = getattr(orch, "_slack_relay_door", None)
    if door is not None:
        unregister_service_handler(SLACK_SOURCE, door)
