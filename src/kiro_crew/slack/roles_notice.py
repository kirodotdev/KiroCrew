"""The owner's one notice that the people they share Slack access with start as guests.

Roles change what a listed person's Slack message can start: a guest needs a saved
line for work that changes something. Everyone already on the list when roles arrive
is a guest, so the first Slack-driven turn that runs with people on the list sends the
owner one Slack DM saying so and what to do first. It is sent once per data home: a
small record in the gateway's ``routing`` directory, beside the people record,
remembers that it went out. With nobody on the list nothing is sent and nothing is
written.

The three Slack doors await :func:`send_if_due` before they build the turn's message,
so its two Slack calls share one short bound. A process tries once. A DM that fails
or runs out of time leaves no record, so the gateway's next start tries again.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.slack import people, shared_access
from kiro_crew.slack.permission_cards import MOVE_ASK

logger = logging.getLogger(__name__)

#: The record that says the notice went out, under the data home.
NOTICE_RELPATH = "routing/slack-roles-notice.json"

NOTICE_TEXT = (
    "The people you share Slack access with now each have a role, and everyone on "
    "your list starts as a guest. For a guest I answer questions, read and explain, "
    "and write drafts in the thread. I start no work that changes something for them "
    "until you allow it.\n"
    "1. Give each person a name: Settings > Messaging Channels > Slack > Share Slack "
    "access. On that page you can also make someone a member, who needs no saved "
    "permission.\n"
    f"2. Then tell me in this DM: {MOVE_ASK}\n"
    "I then show you one card per person for the permissions you taught me as "
    "lessons. Nothing is saved until you press Save."
)

#: How long the DM's two Slack calls may take together: the turn that sends the
#: notice waits for them.
_SEND_TIMEOUT_SECS = 5.0

#: The data homes this process already tried the notice for. One try per start: a
#: Slack call or a record write that keeps failing costs no call on every turn and
#: sends the owner no second copy.
_tried: set[str] = set()


def _mark_sent(data: dict[str, Any]) -> str:
    data["sent"] = True
    return people.OK


async def send_if_due(slack: Any) -> None:
    """Send the owner the notice once, when people are on the shared list. Never raises.

    *slack* is the Slack client of the door that calls. Nothing is sent while the
    list is empty, without an owner id or a client, or when the record says the
    notice went out. A record that cannot be read counts as sent. The record is
    written only when Slack took the message within ``_SEND_TIMEOUT_SECS``.
    """
    try:
        from kiro_crew.config.paths import data_home
        from kiro_crew.slack import handler

        home = str(data_home())
        owner = str(getattr(handler, "_owner_id", "") or "")
        if slack is None or home in _tried or not owner:
            return
        if not shared_access.listed_ids(handler.slack_cfg()):
            return
        # Before the first await: a turn that starts meanwhile sends no second copy.
        _tried.add(home)
        record = await asyncio.to_thread(people.load_record, NOTICE_RELPATH)
        if record is None or record.get("sent"):
            return
        async with asyncio.timeout(_SEND_TIMEOUT_SECS):
            posted = await slack.post_message(await slack.open_dm(owner), NOTICE_TEXT)
        if not posted:
            return
        if await asyncio.to_thread(people.update_record, NOTICE_RELPATH, _mark_sent) != people.OK:
            logger.warning("the Slack roles notice was sent but could not be recorded")
    except Exception:  # noqa: BLE001 - a notice is never worth a failed turn
        logger.debug("the Slack roles notice was not sent; the next start tries", exc_info=True)
