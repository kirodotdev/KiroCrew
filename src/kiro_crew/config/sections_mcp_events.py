"""The ``mcp_gateway.event_subscriptions`` section, in its own module so the integration
sections file stays under its line target. An owner of the :mod:`kiro_crew.config.sections`
facade; ``integration_sections`` imports it by its name there.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta


@dataclass
class McpEventSubscriptionsConfig:
    """``mcp_gateway.event_subscriptions``: sessions subscribed to a local MCP server's events.

    ``rfc-mcp-events.md`` §4.8. Starts and stops the event source with the broker that
    runs it (:mod:`kiro_crew.dashboard.mcp_subscription_switches`).
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Event Subscriptions",
            "Let an agent subscribe its chat to the events (SEP-3415) of a local MCP "
            "server the gateway fronts: subscribe(server, event, arguments, text), "
            "list(kind=sources), list(kind=event) and cancel. Kiro Crew then holds one gateway connection per session and "
            "server, and each event wakes the chat once, as an untrusted turn, also "
            "after a restart. Needs the chat wake inbox (channel_servers.wakes) set. "
            "Default False -- opt-in.",
        ),
    )
    bot_bindings: bool = field(
        default=False,
        metadata=_meta(
            "Bot event source approvals",
            "While on, a subscription a Bot owns is made only from its owner's own turn "
            "with the owner's approval of that server as the Bot's event source, which "
            "that subscribe call gives: the subscription pins the server's command and env "
            "(as fingerprints, never env values) and its event type's events/list schema, "
            "and a change of any of them pauses it with zero wakes. It protects only "
            "subscriptions made or renewed while it is on. "
            "The approval gives the Bot no tool of the server. Off (the default), a Bot's "
            "subscriptions behave as before. Read at each use, so no restart.",
        ),
    )
    bot_user_servers: bool = field(
        default=False,
        metadata=_meta(
            "Bot events from user-level servers",
            "With bot_bindings also on, a Bot may list, describe and subscribe to the "
            "events of a server its own chat does not have, when its owner defined it in "
            "the user-level MCP files, each source only in the owner's own turn in the "
            "Bot's chat. The Bot listens through its own binding and gets none of the "
            "server's tools. Off (the default), such a server reads as one that does not "
            "exist, and a subscription already made on one waits with zero wakes until "
            "this is on again. Read at each use, so no restart.",
        ),
    )
