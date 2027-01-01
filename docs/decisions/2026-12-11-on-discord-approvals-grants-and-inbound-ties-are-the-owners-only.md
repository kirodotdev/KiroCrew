# On Discord, approvals, the auto-approve grants and inbound dashboard ties are the owner's only

Summary: On Discord only the owner (`discord.owner_id` while allow-listed, else the only allowed id) answers tool approvals, gets the YOLO, trusted-session and `spawn_run` grants and drives a dashboard chat from Discord; another allow-listed sender's Approve is a Deny, their thread mid-turn message is queued, and a tie to an allowed thread or another user's DM is outbound only.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-11

## Decision

On Discord an allow-listed sender is no longer an operator: only the channel owner (`discord.owner_id` while it is allow-listed, else the only allowed user id, else nobody) answers tool approvals, gets the YOLO, trusted-session and `spawn_run` grants, and drives a dashboard chat from Discord; any other allow-listed sender's Approve is a Deny, their turns get no prompt and no grant, their mid-turn message in a shared thread is queued instead of steered, and a dashboard tie to an allowed thread or to another user's DM is outbound only.

## Why

- The ruling, as written on the pull request: "On Discord, an allow-listed sender is no longer an operator. Approvals, the auto-approve grants (YOLO, a trusted session, the `spawn_run` hook) and inbound dashboard ties belong to the channel owner only ... A dashboard tie to an allowed thread or to another allow-listed user's DM becomes outbound only; only the owner's own DM ties inbound."
- It settles the question a channel fix left open: "Channels with no owner setting (Discord, …) keep their current rule, where every allow-listed sender is an operator. Whether to add an owner there is a design question, not part of this fix."
- Telegram, Teams and Webex already keep approvals and the grants for the owner; Discord gained an owner setting, so it now follows the same rule.
- The ruling accepts that a team thread tied to the owner's chat no longer sends messages into it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/50949#issuecomment-7607351039 -- the maintainer ruling on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/49782 -- the Not-a-goal note that left Discord as a design question.
- https://github.com/kirodotdev/KiroCrew/pull/43117 -- the owner-only approvals and `/yolo` rule for Telegram, Teams and Webex.
- https://github.com/kirodotdev/KiroCrew/issues/50845 -- the report.
