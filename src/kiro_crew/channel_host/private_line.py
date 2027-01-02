"""The mark on a private line, and the filter that takes such a line out.

Kiro Crew can write one person a line through a Bot's own Slack app
(``kirocrew_channel_slack.private_line`` posts it), and the Bot must not get it. The relay's
journal (:meth:`kiro_crew.channel_host.slack_relay.BotRelay.take`) and the Slack server's
read tools both cut it with :func:`without_lines`. So the rule is here, as
:mod:`kiro_crew.channel_host.listening` is: the server's package imports ``kiro_crew``, and
``kiro_crew`` never imports that package.
"""

from __future__ import annotations

from typing import Any

#: The ``block_id`` of the line. The Rust server (``channel-servers/slack-rs``) has it too.
MARK = "kirocrew_private_line"


def holds_line(said: Any) -> bool:
    """Whether *said* is the marked block, or has it anywhere inside."""
    if isinstance(said, dict):
        return said.get("block_id") == MARK or any(map(holds_line, said.values()))
    return isinstance(said, list) and any(map(holds_line, said))


def without_lines(said: Any) -> Any:
    """*said*, messages as Slack answers them, with no private line in it.

    A marked block goes, and so does an attachment that holds one: a message that quotes
    the line. All other text stays, so nobody can hide a message by writing the mark."""
    if isinstance(said, list):
        return [without_lines(item) for item in said]
    if not isinstance(said, dict):
        return said
    return {
        name: (
            [item for item in part if not holds_line(item)]
            if name in ("blocks", "attachments") and isinstance(part, list)
            else without_lines(part)
        )
        for name, part in said.items()
    }
