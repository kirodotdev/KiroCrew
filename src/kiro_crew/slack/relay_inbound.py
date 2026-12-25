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

An event from a channel a Bot's Slack connection claims (its
``allow_conversations``) is journaled for that Bot's channel server instead
(:mod:`kiro_crew.channel_host.slack_relay`), never routed to the built-in Slack.

The relay waits about 2 seconds for the answer, and asks Slack to send an event
again on a 503: the door answers 503 while the Crew cannot take an event yet (no
Slack client, or an update restart holds new work).
"""

from __future__ import annotations

import asyncio
import contextlib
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
    """Whether relay mode is taking Slack events: a door, a client, a workspace not refused."""
    door = getattr(orch, "_slack_relay_door", None)
    return (
        door is not None
        and orch.slack is not None
        and getattr(door, "workspace_ok", None) is not False
    )


def _kind_and_route(body: Any) -> Optional[tuple[str, str, str]]:
    """``(kind, team, channel)`` for a body the relay carries, else ``None``.

    The same fields the relay's delivery table reads: an event's outer
    ``team_id`` and ``event.channel`` (a reaction's ``event.item.channel``, only
    on a message: a reaction to a file names no channel); a click's ``team.id``
    and ``channel.id``.
    """
    if not isinstance(body, dict):
        return None
    if body.get("type") == "event_callback":
        event = body.get("event")
        event = event if isinstance(event, dict) else {}
        if event.get("type") == "reaction_added":
            item = event.get("item")
            on_message = isinstance(item, dict) and item.get("type") == "message"
            channel = item.get("channel") if isinstance(item, dict) and on_message else None
        else:
            channel = event.get("channel")
        team = body.get("team_id")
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
        #: The channel of the latest event taken: bound to this Crew, so the
        #: relay's answer door accepts it beside ``auth.test`` and ``users.info``.
        self.last_channel = ""
        #: The workspace validation's verdict once it could run; None before.
        self.workspace_ok: Optional[bool] = None
        self._validation_lock = asyncio.Lock()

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
        self.last_channel = channel
        workspace = await self._workspace_validated()
        if workspace is not True:
            # None: the check could not run yet (the relay will have Slack send
            # the event again). False: the workspace is refused.
            return 503 if workspace is None else 403
        bots = getattr(orch, "_bot_slack_relay", None)
        if bots is None and not getattr(orch, "_bot_slack_settled", False):
            from kiro_crew.channel_host.slack_relay import configured_claims

            if channel in configured_claims(orch):
                # The channel host has not built the Bots' relay yet: held, so the
                # relay has Slack send it again, never answered by the built-in Slack.
                return 503
        if bots is not None and bots.claimed(channel):
            # A channel a Bot's conversation list names is that Bot's, never the
            # built-in Slack's: journaled for its channel server before the answer.
            try:
                await bots.take(kind, body, channel)
            except OSError as exc:
                # Not taken: the relay has Slack send it again.
                logger.warning("a relayed Slack event for a Bot was not journaled: %s", exc)
                return 503
            return 200
        admitted: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self._route(kind, body, admitted), name="slack-relay-event")
        orch._handler_tasks.add(task)
        task.add_done_callback(orch._handler_tasks.discard)
        # Admission is the one step that may refuse; routing runs after the answer.
        return 200 if await admitted else 503

    async def _workspace_validated(self) -> Optional[bool]:
        """The workspace validation socket mode runs at start-up, run before the first event.

        Start-up's ``auth.test`` has no bound channel yet, so the relay refuses it
        and the gate cannot see the workspace. Here a bound channel is known
        (``last_channel``), so the same gate (allowlist and governance posture)
        runs for real, once, before any event is routed. ``None`` while it could
        not reach Slack (asked again on the next event); ``False`` when refused.
        """
        from kiro_crew.platform import current_context
        from kiro_crew.slack.enterprise import validated_self_user_id

        async with self._validation_lock:
            if self.workspace_ok is None:
                orch = self._orch
                gate = current_context().slack_gate.validate_enterprise
                ok = await asyncio.to_thread(
                    gate, orch._bot_token, extra_ids=orch._cfg.slack_enterprise_ids
                )
                if not validated_self_user_id():
                    # auth.test did not answer (the gate caches the bot's own id
                    # only from an answer): not a verdict, asked again next event.
                    logger.warning("relayed Slack workspace could not be validated yet")
                elif not ok:
                    logger.error("relayed Slack workspace failed enterprise validation")
                    self.workspace_ok = False
                    orch._slack_connect_error = "workspace failed enterprise validation"
                else:
                    self.workspace_ok = True
            return self.workspace_ok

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
    from kiro_crew.slack.web_api import async_web_client, system_proxy_off_loop

    if not orch._slack_enabled:
        return
    if not await events.prepare_slack(orch, check_workspace=False):
        return
    # As init_socket_mode does: slack.shared_access checks each listed id with this
    # client (users.info), and code channels probe the install with it. In relay
    # mode it calls the relay's answer door (install_relay_route), on no Slack token.
    web_client = async_web_client(orch._bot_token, proxy=await system_proxy_off_loop())
    install_shared_access(web_client)
    events._wire_slack_code_capability_probe(orch, web_client)
    orch._slack_relay_door = SlackRelayDoor(orch, seen)
    register_drain(_CHANNEL, lambda session_key: _drain_slack_queue(orch, session_key))


def install_relay_route(orch: GatewayOrchestrator) -> None:
    """Point every Slack client built from now on at the relay's answer door.

    Called at boot before the first client is built. The address and the host
    token are read at each call from the relay connection serving then.
    """
    from kiro_crew.relay_client.services import host_credential
    from kiro_crew.slack.web_api import RelayRoute, relay_api_url, use_relay

    def api_url() -> str:
        credential = host_credential()
        return relay_api_url(credential.host_url or "") if credential is not None else ""

    def host_token() -> str:
        credential = host_credential()
        return credential.token if credential is not None else ""

    def admitted() -> bool:
        door = getattr(orch, "_slack_relay_door", None)
        return door is not None and door.workspace_ok is True

    use_relay(
        RelayRoute(
            api_url=api_url,
            host_token=host_token,
            gate_channel=lambda: _gate(orch),
            workspace_admitted=admitted,
        )
    )


def _gate(orch: GatewayOrchestrator) -> str:
    """A channel bound to this Crew: the latest relayed event's, else a configured one."""
    door = getattr(orch, "_slack_relay_door", None)
    if door is not None and door.last_channel:
        return str(door.last_channel)
    configured = [*getattr(orch._cfg, "slack_channels", {}), *sorted(orch._tracking_channels)]
    # Then a Bot's own channel: a Crew whose relayed channels are all Bots' has no other.
    bots = getattr(orch, "_bot_slack_relay", None)
    configured += sorted(bots.claims) if bots is not None else []
    return next((c for c in configured if isinstance(c, str) and c.startswith(("C", "G"))), "")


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
    # Best-effort: a closed terminal must not end the boot that opened the door.
    with contextlib.suppress(Exception):
        print("👻 Kiro Crew gateway takes Slack events from the Kiro relay")
    return True


def close_relay_door(orch: GatewayOrchestrator) -> None:
    """Stop taking relayed Slack events (gateway stop)."""
    door = getattr(orch, "_slack_relay_door", None)
    if door is not None:
        unregister_service_handler(SLACK_SOURCE, door)
