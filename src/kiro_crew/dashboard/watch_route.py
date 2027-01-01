"""Which engine a ``monitor_watch`` or ``monitor_start`` with no ``deliver`` arms on
(``dashboard.session_directive_apply_monitor``).

With ``channel_servers.watches_on_events`` off (the default), or a start fact false
(``dashboard.watches_on_events.routes``), the answer is today's engine, always, and
nothing here reads more. On, an arm goes to the Event service only in the shape that runs
there as it runs today, else today's engine takes it, as the quiet-time schedule's
``route`` sends a loop there only when it can run it (``schedule_bridge.route``):

- a dashboard chat saved on this computer, not a Bot's own thread nor a crew or member
  chat, with no loop of the
  service's own, loop job or watch on MCP events in it (one automation per chat: today's
  engine then refuses or replaces as it does), and a bound Event source whose rows are
  read, offering ``kirocrew-watch`` and letting this chat use it;
- the signing key readable, so the wake can say whether it follows the chat's mode;
- ``monitor_watch``: one GitHub pull request with no ``also_wake_on``;
- ``monitor_start``: gated, with no banner, no ``watch`` and no ``{{STOP_FILE}}``, a
  message that fits the watch row once redacted, naming one github.com pull request and no
  session, as the events arm infers it (``autonudge.infer_subject``).
"""

from __future__ import annotations

import asyncio
from typing import Any


async def routes_to_events(
    state: Any, session_key: str, binding: str, args: dict[str, Any], *, slot: Any, gated: bool
) -> bool:
    """Whether this arm goes to the Event service under the switch (see the module).
    *binding* is the arm's structured binding key (``_structured_binding``)."""
    from kiro_crew.dashboard import watches_on_events

    if "deliver" in args or not watches_on_events.routes():
        return False
    return await _eligible(state, session_key, binding, args, slot=slot, gated=gated)


async def _eligible(
    state: Any, session_key: str, binding: str, args: dict[str, Any], *, slot: Any, gated: bool
) -> bool:
    from kiro_crew.autonudge import get_instance, is_channel_key
    from kiro_crew.autonudge_service import event_bridge
    from kiro_crew.channel_host import bot_inbox, wake_rights
    from kiro_crew.dashboard.mcp_event_sink import binding_of, gateway_owned
    from kiro_crew.events.api import WATCH_SERVER
    from kiro_crew.scheduling.chat_wakes import conversation_of

    svc = get_instance()
    if not binding or is_channel_key(binding) or svc is None or event_bridge.unread(svc):
        return False
    if svc.get_by_slot(binding, events=True) is not None:
        # The chat holds a loop, a loop job or a watch on MCP events, running, paused or
        # stopped: today's engine answers, so a chat never gets a second automation here.
        return False
    slot = slot if slot is not None else state._slots.get(binding)
    chat = conversation_of(slot) if slot is not None else None
    if chat is None or await bot_inbox.own_address(state, chat.tab) is not None:
        return False  # Not saved yet, or a Bot's own thread.
    if str(getattr(slot, "mode", "")) in {"crew", "member"}:
        # Such a chat runs a wake only with the self-arm record today's engine keeps.
        return False
    if not await asyncio.to_thread(wake_rights.key_readable):
        return False
    if not (_gated_shape(args, binding) if gated else _typed_shape(args)):
        return False
    found = getattr(state, "_mcp_events", None)
    if found is None or WATCH_SERVER not in await gateway_owned(state, found, session_key):
        return False
    # The chat may use the watch server itself, as the events arm asks when it saves the
    # row; with no yes the arm stays with today's engine and its own authorization.
    allowed = await found.source._permitted(
        session_key,
        WATCH_SERVER,
        binding_of(slot),
        to=chat.inbox,
        # The qualified names the row's own permission check asks (``mcp_owned_watch``).
        tool="kirocrew-core/monitor_start" if gated else "kirocrew-core/monitor_watch",
    )
    return allowed is True


def _typed_shape(args: dict[str, Any]) -> bool:
    return args.get("kind") == "github_pull_request" and not args.get("also_wake_on")


def _gated_shape(args: dict[str, Any], binding: str) -> bool:
    """Gated, with no banner and no ``watch``, and a message whose subject the arm would
    resolve to one github.com pull request without reading the session log (a bare
    ``PR <number>`` goes to today's engine, which reads it)."""
    from kiro_crew import autonudge
    from kiro_crew.events import pr_watch_gated
    from kiro_crew.monitoring import gated_rules
    from kiro_crew.probes import GH_PR

    if args.get("gate") is False or str(args.get("banner") or "").strip() or args.get("watch"):
        return False
    message = str(args.get("message") or "")
    judge = args.get("judge") if isinstance(args.get("judge"), dict) else None
    if "{{STOP_FILE}}" in message or gated_rules.names_a_session(message, judge):
        return False  # A watch on MCP events has no stop file.
    if not pr_watch_gated.message_fits(message):
        return False  # Today's engine takes a longer message.
    target = autonudge.infer_subject(message, judge, slot_key=binding)
    # Only an explicit github.com pull request: a default-host one may be another server's.
    return target is not None and target.kind == GH_PR and target.host_key == "github.com"
