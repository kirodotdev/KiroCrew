# The chat's approval menu sets this chat only, and the new-chat default and moving open chats live in Settings

Summary: The composer's approval menu sets this chat only, with one short line per mode and links to View mode details and to Settings > Chat > Sessions > Default Approval Mode; that row sets the new-chat default (new chats only, no policy-disabled mode), and its "Apply to open chats" switch, off by default and reset on a new pick or reload, moves every open chat the owner drives when turned on, own picks included, as the All chats pill did (supersedes the 2026-12-20 All chats pill entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22
Supersedes: 2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md

## Decision

The composer's approval menu sets the mode of the chat it sits in and nothing else: it has no All chats pill and no line about all chats, one checkmark on this chat's mode, and one short line under each mode; its "View mode details" link opens Settings > Security > How approvals work at an "Approval modes" section with each mode's full text, and its "Change default mode" link opens Settings > Chat > Sessions > Default Approval Mode with the row highlighted. That row sets `dashboard.default_approval_mode`, the mode new plain chats the owner starts open on (Normal is stored as `off`), and a pick there reaches new chats only. An "Apply to open chats" switch under the row, off by default, puts every open chat the owner drives on that mode when turned on, a chat with its own pick included, exactly as the 2026-12-20 pill did (Approve for me is still Normal where a chat cannot hold it); crewmate chats keep their own mode. Picking another default turns the switch back off, and it is off again after a reload: it is not saved. The row's (i) is the only explanation; it has no button and no receipt lines. The row offers no mode the `approval_modes` policy disables. YOLO, crewmates, channels, schedules, Bots and agents are unchanged, and who may use these controls is unchanged by this entry (the teammate ruling, https://github.com/kirodotdev/KiroCrew/issues/56814#issuecomment-7932962214, is recorded separately).

## Why

- The maintainer's ruling, on #56900: "Maintainer decision: the chat approval menu sets this chat only and drops the All chats pills. The default for new chats moves to Settings > Chat > Sessions > Default Approval Mode, and a "Use in open chats too" button there moves every open chat, own picks included. This supersedes docs/decisions/2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md."
- The maintainer's restatement for the shipped design, on #56900: "Maintainer decision, restated for the shipped design (settled with the UX designer on 2026-12-22): the chat approval menu still sets this chat only, and its links read 'View mode details' (to Settings > Security > How approvals work > Approval modes) and 'Change default mode'. Settings > Chat > Sessions > Default Approval Mode sets the mode new chats start on. Under it, an 'Apply to open chats' switch, off by default, applies that default to every open chat the owner drives when turned on, chats set by hand included; crewmate chats keep their own mode. Picking another default turns the switch back off, and it shows off again after a reload: it is not saved. The explanation lives only in the Default Approval Mode (i). The earlier 'Use in open chats too' button and its receipt lines are removed. This supersedes docs/decisions/2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md, as the ruling above did."
- The menu held two scopes in one row: a row pick changed this chat, the pill beside it changed every open chat and new chats. Splitting them puts each control where its reach is plain (UX designer's mockups, images 9-12 on #56900, and the switch mockup settled with the UX designer on 2026-12-22).
- The full text of each mode lived in hover bubbles a touch user rarely opens; it now has a page of its own.
- What reaches every open chat does not change: turning on "Apply to open chats" is the 2026-12-20 pill's press, moved to Settings. Resetting it on a new pick and on reload keeps it from ever applying a mode the owner did not choose to apply.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56900#issuecomment-7941211839 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/56900#issuecomment-7970921106 -- the maintainer's restatement for the shipped switch and labels.
- https://github.com/kirodotdev/KiroCrew/issues/56900 -- the design and its mockups.
- `docs/decisions/2026-12-20-the-all-chats-pill-reaches-every-chat-and-turns-off.md`: the pill and the menu line this replaces; its reach is kept.
