# The chat's approval menu sets this chat only, and the new-chat default and moving open chats live in Settings

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md

## Decision

The composer's approval menu sets the mode of the chat it sits in and nothing else: it has no All chats pill and no line about all chats, one checkmark on this chat's mode, and one short line under each mode; its "How approvals work" link opens Settings > Security > How approvals work at an "Approval modes" section with each mode's full text, and its "Change default mode" link opens Settings > Chat > Sessions > Default Approval Mode with the row highlighted. That row sets `dashboard.default_approval_mode`, the mode new plain chats the owner starts open on (Normal is stored as `off`), and a pick there reaches new chats only. "Use in open chats too" under the row puts every open chat the owner drives on that mode, a chat with its own pick included, exactly as the 2026-12-20 pill did (Approve for me is still Normal where a chat cannot hold it). The row offers no mode the `approval_modes` policy disables. YOLO, crewmates, channels, schedules, Bots and agents are unchanged, and who may use these controls is unchanged by this entry (the teammate ruling, https://github.com/kirodotdev/KiroCrew/issues/56814#issuecomment-7932962214, is recorded separately).

## Why

- The maintainer's ruling, on #56900: "Maintainer decision: the chat approval menu sets this chat only and drops the All chats pills. The default for new chats moves to Settings > Chat > Sessions > Default Approval Mode, and a "Use in open chats too" button there moves every open chat, own picks included. This supersedes docs/decisions/2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md."
- The menu held two scopes in one row: a row pick changed this chat, the pill beside it changed every open chat and new chats. Splitting them puts each control where its reach is plain (UX designer's mockups, images 9-12 on #56900).
- The full text of each mode lived in hover bubbles a touch user rarely opens; it now has a page of its own.
- What reaches every open chat does not change: "Use in open chats too" is the 2026-12-20 pill's press, moved to Settings.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56900#issuecomment-7941211839 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/56900 -- the design and its mockups.
- `docs/decisions/2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md`: the pill and the menu line this replaces; its reach is kept.
