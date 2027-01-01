# Several bots are paused or resumed at once from the Bots page list

Summary: The Bots page count line has one owner-only menu, Pause bots… / Resume bots…, whose dialog lists the listed Bots in that state from a fresh read, nothing ticked, and runs the per-Bot pause for each ticked one, then names which were paused or resumed, which are still finishing a turn and which could not be; a per-row Pause, a Stopping state and pausing from a channel, the command line or a tool are declined.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

The Bots page roster's count line ("N bots") carries one **Pause or resume bots**
menu (icon and text), shown to the dashboard owner only (once the owner check
answered owner), never while the count line shows its dash and only while a Bot
is listed, with **Pause bots…** (while a listed Bot is not paused) and **Resume
bots…** (while one is paused); each opens one
dialog that lists, from a roster read made when it opens, the Bots the page lists in
that state (never a Bot on another crew), nothing ticked, with a Select all checkbox
and one **Pause N bots** / **Resume N bots** action that is the confirmation. The
press runs the per-Bot pause of
`2026-12-01-a-bot-is-paused-and-resumed-from-its-profile-card-with-the-crews-pause.md`
one Bot at a time in list order (Pause opens each ticked Bot's thread first and
pauses nothing for a slug whose thread belongs to another Bot), cannot be closed
while it runs, and ends saying by name which Bots were paused or resumed, which were
paused but are still finishing a turn the stop could not end, and which could not be.

Declined:

- A Pause button on each roster row: each row already holds the row button and
  the star, the profile card covers one Bot and this dialog several.
- A separate Stopping state: Pause marks a Bot Paused in the same request that
  stops its turns, and the result names any Bot whose turn is still finishing.
- Pausing from a channel, the command line or a tool: the request does not ask for
  it and no crew has it either; a new request would be its own issue.

The automatic pause when the owner is not on call (#36916) is unchanged. This entry
does not supersede the 2026-12-01 entry, which decided the per-Bot pause.

## Why

- The request asks to select several Bots and pause or resume them together, with
  a confirmation that names the Bots affected; reusing the per-Bot pause keeps one
  meaning of "paused" for a Bot, whichever door paused it.
- The count line held no control, so the menu adds no third control to any row.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43483#issuecomment-7366053436 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43483 -- the issue.
