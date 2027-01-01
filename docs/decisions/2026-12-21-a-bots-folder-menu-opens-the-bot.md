# A Bot's folder opens a menu that holds only the way to its Bot, and every folder count sits last in its row

Summary: A right-click or ⋯ on a Bot's home folder, or on a folder inside it the person may not delete, opens Kiro Crew's own menu with one item, **Open <Bot>**, which opens the Bot on the Bots page (disabled while no roster row names it), with no write; an empty folder inside the home keeps its Delete-folder-only menu; every folder row draws its count last, after its buttons, in the list and board views.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21

## Decision

A right-click, long-press or ⋯ on a Bot's home folder, or on a folder inside it
that the person may not delete, opens Kiro Crew's own folder menu with one item,
**Open <Bot>**, which opens that Bot on the Bots page on Sessions. The item is
disabled while no roster row names the Bot, and in the IDE's embedded Sessions
pane. The menu offers no rename, move, delete, new chat or new subfolder, and
the row has no new-chat or conductor button. An empty folder inside the home
keeps its **Delete folder** only menu.
Every folder row, in the list view and in a board column, draws its session
count as its last item, after the row's buttons, so all counts share one column.
This replaces, for the menu only, "The home's menu stays closed." in
`docs/request-for-change/rfc-bot-subfolder-person-delete.md` §1. The home folder
itself stays the Bot's, as the 2026-11-17 entry says.

## Why

A person who right-clicked a Bot's home folder got the browser's text menu, and
the folder's count did not line up with the other folders' counts. The person
had no way to manage the folder or remove it from the sidebar. On the Bots page
the person can turn off the Bot's sessions in their list, which takes the folder
out of the list, or delete the Bot, which gives the folder back as an ordinary
folder. The maintainer stated the ruling on the issue.

## Evidence

- Maintainer ruling: https://github.com/kirodotdev/KiroCrew/issues/56670#issuecomment-7925108939
- Report: https://github.com/kirodotdev/KiroCrew/issues/56670
