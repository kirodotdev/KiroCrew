"""Platform caps a rendered card is measured against, after redaction.

Each value is the platform's own documented cap, never a tighter house number,
except where a platform has no such field (said beside the value). That is what
lets a migrated builder declare ``Fit.REFUSE`` on text it never cut: a payload Slack
accepts today is under every cap here, so it still renders. A caller can pass
tighter :class:`Limits` to ``render``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    blocks: int
    section_text: int
    context_items: int
    buttons: int
    button_label: int
    button_value: int
    action_id: int
    block_id: int
    #: The whole message text, for a platform that draws a card as one text
    #: (Discord's ``content``); 0 where the blocks carry the text.
    content: int = 0
    #: Button rows a message holds and buttons a row holds; 0 where buttons are
    #: counted per block only.
    rows: int = 0
    row_buttons: int = 0
    #: A confirm dialog's title, its text, and each of its two buttons; 0 where the
    #: platform has no such dialog and draws the button alone.
    confirm_title: int = 0
    confirm_text: int = 0
    confirm_button: int = 0


#: Block Kit, from https://docs.slack.dev/reference/block-kit/ : blocks per message,
#: the section block's text (also the cap on a context element's text), the
#: context block's elements, the actions block's elements, and the button
#: element's text, value and action id. ``block_id`` is every block's id. The
#: confirmation dialog object's title, text, and confirm and deny buttons.
SLACK_LIMITS = Limits(
    blocks=50,
    section_text=3000,
    context_items=10,
    buttons=25,
    button_label=75,
    button_value=2000,
    action_id=255,
    block_id=255,
    confirm_title=100,
    confirm_text=300,
    confirm_button=30,
)


#: Discord, from https://discord.com/developers/docs/resources/message and
#: .../interactions/message-components : a message's ``content``, its action rows,
#: the buttons a row holds, a button's label and its ``custom_id``. A section is a
#: part of the content, so it takes the content's cap. Discord has no block count,
#: context element count, button value or block id: those carry Slack's numbers, and
#: the content cap is what bounds a card.
DISCORD_LIMITS = Limits(
    blocks=50,
    section_text=2000,
    context_items=10,
    buttons=25,
    button_label=80,
    button_value=100,
    action_id=100,
    block_id=100,
    content=2000,
    rows=5,
    row_buttons=5,
)
