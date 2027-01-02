# The All chats pill reaches every chat the owner drives, own picks included, and the lit pill turns All chats off

Summary: Pressing a mode's All chats pill puts every open chat the owner drives on it, own picks included, and sets it as the new-chat default; pressing the lit pill stores `off`: new chats open on Normal, open chats keep their mode, no pill is lit (supersedes the 2026-12-15 four-modes entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20
Supersedes: 2026-12-15-the-chat-picker-has-four-modes-each-with-an-all-chats-pill.md

## Decision

Pressing a mode's All chats pill puts every open chat the owner drives on that mode, a chat with its own pick included, and makes it the mode new plain chats open on (`dashboard.default_approval_mode`); pressing the lit pill again turns All chats off (stored as `off`): new chats open on Normal, open chats keep the mode they have, and no pill is lit; the pill reads "Set all chats" ("All chats on" while lit) and one line in the menu says it changes every open chat, chats set by hand included; a row pick still changes only its chat; Approve for me is still Normal where a chat cannot hold it, and YOLO, crewmates, channels, schedules, Bots and agents are unchanged.

## Why

- A maintainer's product decision on 2026-12-20: the owner presses All chats to set every chat at once, so a chat's own pick no longer holds it back, and the pill needs a way back to "no default" that does not light Normal.
- The pill now changes chats the owner set by hand, so its label is a verb and its reach is in view, not only in a hover tooltip.
- Pressing Trust's pill now also moves a chat where the owner had picked Normal to Trust; the owner accepted that as the meaning of "All chats".

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56226 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/pull/56257#issuecomment-7896189181 -- the follow-up ruling on the pill's label and visible reach.
- `docs/decisions/2026-12-15-the-chat-picker-has-four-modes-each-with-an-all-chats-pill.md`: the own-pick rule this replaces.
