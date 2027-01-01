# The chat picker has four modes, each with an All chats pill, and a chat's own pick wins

Summary: The chat picker offers Normal, Reads, Approve for me and Trust, each with an All chats pill that sets `dashboard.default_approval_mode` for new plain chats and applies it to open plain chats with no own pick; a chat's own pick wins, Approve for me is Normal where a chat cannot hold it, and the composer shows only the mode name (supersedes the 2026-12-12 start-in-Trust entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15
Supersedes: 2026-12-12-the-owner-may-start-every-new-chat-in-trust.md

## Decision

The chat approval picker offers Normal, Reads, Approve for me and Trust, each row with an "All chats" pill that sets `dashboard.default_approval_mode` (the one store) as the mode for new plain chats and applies it to every open plain chat the owner drives that has no pick of its own; a mode picked in a chat is that chat's own (a persisted bit) and All chats leaves it, except the chat the pill was pressed in; Approve for me is reached only where the chat can hold it and is Normal elsewhere; the composer shows only the mode name, with no "all chats" or "whole gateway" badge; and the Settings > Chat > Sessions start-mode row gives way to the pill.

## Why

- The owner's rulings for the security-modes redesign, restated on the public issue: four modes with Reads kept, an All chats pill per row, a chat's own pick wins, one store, no badge in the session.
- The owner set Trust on all chats as the move for people who used YOLO only to stop per-tool prompts, so the start default now also reaches the open chats, as a press of the pill does.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7758521847 -- the maintainer's ruling.
- `docs/decisions/2026-12-12-the-owner-may-start-every-new-chat-in-trust.md`: the start default this widens.
