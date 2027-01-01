# A folder menu lists its recently closed sessions

Summary: A sidebar folder's ⋯ and right-click menus carry a **Recently closed** submenu: up to 5 sessions filed in that folder (not its sub-folders) and not open in a tab, newest close first, read from the History listing on the server and reopened through History's resume; a folder with none shows a disabled row saying so
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

A chat-sidebar folder's ⋯ and right-click menus, a board column's folder menu
included, carry one **Recently closed** submenu, never on a Bot-managed folder,
listing up to 5 sessions filed in that folder (not its sub-folders) that are not
open in a tab, newest close first, each with its title and when it was closed. The
list comes from the History listing on the server (`GET /api/sessions` with
`folder_id`) when the submenu opens, and a click reopens the session through
History's resume. When the folder has no such session, the submenu shows a
disabled "No recently closed sessions" row.

Declined:

- A list built in the browser from the loaded History page: the page holds only
  the newest sessions, so it misses older ones filed in the folder.
- A sub-folder's sessions in its parent's list: each sub-folder has its own menu.
- Disabling the item itself when the folder's count of History sessions is 0,
  which the decision comment also named: the browser's copy of that count is not
  refreshed when a session closes, so a folder that has just gained a closed
  session would read as empty. The submenu's own read decides instead.

## Why

- After a reload, or from another tab, the in-memory ⌘⇧T list is gone, and the
  History pane is the only way back to a session closed from a folder.
- It only adds to the folder menu and the History listing.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43202#issuecomment-7261852687 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43202 -- the issue.
