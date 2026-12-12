"""Drop a Slack button click that Slack sent again.

Slack sends a click again when its first delivery was not answered in time; a
click relayed by the Kiro relay can arrive twice that way. Acting on it twice
would, for example, approve one tool call twice or post one answer twice.
"""

from __future__ import annotations

from kiro_crew.slack.events_inbound import SeenCache

#: Button clicks already routed.
_SEEN_CLICKS = SeenCache()


def click_seen_before(payload: dict, action: dict) -> bool:
    """Whether this exact click was routed already; marks it seen otherwise.

    A click is who, where, which control, and Slack's ``action_ts`` for it. A click
    without ``action_ts`` is never dropped.
    """
    action_ts = action.get("action_ts")
    if not isinstance(action_ts, str) or not action_ts:
        return False
    key = "\x1f".join(
        (
            str((payload.get("user") or {}).get("id", "")),
            str((payload.get("channel") or {}).get("id", "")),
            str((payload.get("container") or {}).get("message_ts", "")),
            str(action.get("action_id", "")),
            str(action.get("block_id", "")),
            action_ts,
        )
    )
    return _SEEN_CLICKS.check_and_add(key)
