# A Discord with thread IDs and no allowed user ID says so in the session menu, and its target list stays as it is

Summary: When the channel targets hold Discord threads and no Discord DM, the session menu ends with an "Add your Discord user ID" row that opens the Discord settings; the target list gains no placeholder DM, and the agent's context gets no Discord-only section.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

When the channel targets hold Discord threads and no Discord DM, the
whole-session menu ends with an "Add your Discord user ID" row that opens
Settings → Messaging Channels → Discord; the target list gains no placeholder
DM, and the agent's context gets no Discord-only section.

## Why

- Without an allowed user ID Discord ignores every message, threads included,
  yet the menu offered thread links and no DM with nothing saying why.
- A placeholder DM target would also feed the owner rule
  (`2026-11-08-a-channel-names-its-owner-only-from-one-configured-dm.md`), the
  send tool's targets and mirror delivery.
- The agent's documentation search already answers how to reach a Bot from
  Discord, and a Discord-only prompt section would change the rules every
  channel shares.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42095 -- the report, items 4
  and 5.
- https://github.com/kirodotdev/KiroCrew/issues/42095#issuecomment-7235825708 --
  the maintainer decision on the issue.
