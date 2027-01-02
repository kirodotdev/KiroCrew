# A conductor mode chat shows the Board and no Dashboard tab

Summary: A conductor mode chat (a root or one of its crew members) shows the Board and no Dashboard tab (strip, + menu, composer chip); a stored Dashboard tab is kept and shows again when the chat leaves conductor mode; normal chats, Bot chats, sessions under a Bot and the LTS edition keep the Dashboard tab; the gateway still adopts `goal-board` and names it in `[DASHBOARD]`, so the Conductor still skips its intro card and writes no in-chat board (supersedes in part the 2026-10-13 skip-intro entry: in a conductor mode chat the Board takes the Dashboard tab's role).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-11-28
Supersedes: 2026-10-13-conductor-with-a-dashboard-tab-skips-its-intro-card.md (in part: in a conductor mode chat the Board is the tab that shows the task board and lets the Conductor skip its introduction card, in place of the Dashboard tab)

## Decision

In a conductor mode chat (a conductor mode root or one of its crew members) the side
panel shows the **Board** and no **Dashboard** tab: no tab on the strip, no row in the
+ menu, and the composer's conductor mode chip opens none. A Dashboard tab already
stored for the chat is kept, and shows again when the chat is no longer in conductor
mode. A normal chat, a Bot's chat, a session under a Bot and the LTS edition
(conductor mode off) keep the Dashboard tab as it is.

What the gateway does is unchanged. A root that turns conductor mode on still adopts
the `goal-board` page, and its `[DASHBOARD]` block still names that page, so the
Conductor still skips its introduction card and writes no in-chat "Task board". The
block tells the Conductor to call it the board in the side panel, since the person's
tab for it is the Board. Everything else in the 2026-10-13 entry applies unchanged.

## Why

- The maintainer asked for it: "let us get back 29218 so "dashboard" will be hidden to
  conductor mode, but keep the main "board". Notice that the change is for conductor
  mode only, not influencing normal sessions and Bot."
- The Board and the Dashboard tab of a conductor mode chat draw the same work-ledger
  tasks, and the Board carries the page's Reply buttons.
- This reverses the 2026-11-03 closing note on pull request 29218 ("some users may
  still want the Dashboard tab in Ultra Mode, so hiding it is too much for now").

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/44087#issuecomment-7243931814 -- the
  maintainer's ruling, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/44087 -- the pull request that adds this
  entry and makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/44049 -- the issue that states the
  ask.
- https://github.com/kirodotdev/KiroCrew/pull/29218 -- the earlier pull request for
  the same hide, closed on 2026-11-03.
