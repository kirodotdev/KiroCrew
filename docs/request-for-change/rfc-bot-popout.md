---
title: Pop out a Bot into its own window, the same way as a session
summary: "Proposes popping out a Bot into its own window, `/popout/bot?member=<id>`, one window per Bot holding its chat and tabs, with the session pop-out's controls and wording. Nothing built; answers [#62562](https://github.com/kirodotdev/KiroCrew/issues/62562). Verified at `18f8149f89`: a session, artifact, app, file and terminal pop out (`/popout/*` in `website/src/App.tsx`, coordinated by `utils/popoutController.ts`), a Bot does not."
status: draft
author: molladair, with Kiro Crew
created: 2026-12-29
last-audited: 2026-12-29
audited-at: 18f8149f89
doc-pr: 0
implementation-prs: []
tracking-issues: [62562]
supersedes: []
superseded-by: []
---

# RFC: Pop out a Bot into its own window

**Status:** draft. Nothing built; it changes no code. Answers
[#62562](https://github.com/kirodotdev/KiroCrew/issues/62562). The Bot chat page
changes only with an accepted RFC and a maintainer's approval
(`website/AGENTS.md`), so no code is written until this document is accepted.
Read at main `18f8149f89`.

## 1. Summary

A chat session can be popped out into its own browser window. A Bot cannot. This
RFC adds a per-Bot pop-out that copies the session pop-out in every visible
detail: the same icon, labels, "Popped out" state, one window per Bot, and a
"Return" control. The window holds one Bot: its standing thread and composer, and
its side-panel tabs (Dashboard, Sessions and the "+" that opens more). It has no
global navigation and no sessions sidebar.

## 2. Problem

To talk to a Bot while working in a session, a person switches between
`/members` and `/chat`, or opens a second full dashboard tab. That tab repeats
all navigation and has no way back. People keep Bots as long-lived teammates
and work in sessions at the same time, so a Bot should be able to sit beside the
work or on a second screen. Sessions, artifacts, apps, files and the terminal
pop out already (`/popout/chat`, `/popout/artifact`, `/popout/app`,
`/popout/file`, `/popout/terminal` in `website/src/App.tsx`). Bots are the one
object that does not.

## 3. Goals

- One Bot, one window, built on the pop-out machinery that exists.
- Same controls, icons and wording as the session pop-out. A person who knows one
  knows the other.
- The window carries the Bot's tabs, not only its chat. Decided by the issue
  author: a Bot is more than its chat, and its Dashboard is part of why it is
  kept open beside work.

## 4. Non-goals

- Popping out the Bots area as a whole, with the roster and switching between
  Bots ([#26375](https://github.com/kirodotdev/KiroCrew/issues/26375)).
- A Bot chat as a side panel or split pane
  ([#35977](https://github.com/kirodotdev/KiroCrew/issues/35977)).
- A new Bot feature, a new setting, or any change to what a Bot does.
- Desktop-shell window chrome (see `rfc-standalone-app-windows.md`).

## 5. Design

### 5.1 Entry points

| Place | Control | Source of the pattern |
|---|---|---|
| Bot header, top-trailing, after Search | Icon button, `ExternalLink` size 15, tooltip "Pop out to window" | `pages/chat/page/ChatTitleOverlay.tsx` |
| A new Bot row menu in the Bots list | Menu item "Pop out to window", `ExternalLink` size 13 | `components/SessionActionsMenu.tsx` |

The Bot header's controls are round glass buttons (`liquid-glass glass-thin`,
as its Search button), so the pop-out button, the "Popped out" chip and
"Return" take that look there. Icon, size, label and accent colour stay the
session pop-out's.

A Bot row in the Bots list has no menu today. This adds one, opened by
right-click on the row, holding only the pop-out row. It reuses the session row
menu's component styling and adds no other item.

### 5.2 While popped out

| Place | Shows |
|---|---|
| Bot header (main window) | The button becomes the accent "Popped out" chip (`ExternalLink` 13). A click focuses the window. |
| Bot row menu (main window) | "Focus popped-out window" with the `Monitor` icon. |
| Inside the pop-out window | A "Return" control (`Undo2`). It closes the window and shows the Bot in the main window. |

### 5.3 The window

- Route `/popout/bot?member=<id>`, a new `<Route>` beside the other
  `/popout/*` routes, with a frame component modeled on `pages/PopoutFrame.tsx`.
- Coordination goes through the existing `popoutController`
  (`utils/popoutController.ts`): a BroadcastChannel, a heartbeat, window-handle
  dedupe and popup-blocker observability. A new `utils/botPopout.ts` specializes
  it as `utils/chatPopout.ts` does: channel name, URL shape, window name and the
  `returnSelfToMain` fallback (the Bots page for that Bot).
- One window per Bot: the window name derives from the Bot id, so `window.open`
  focuses the existing window even after the opener lost its handle, for example
  after a main-window refresh.
- Content: that one Bot as it looks on the Bots page, meaning its standing thread,
  composer and its side panel with the tabs it has on main: Dashboard, Sessions,
  and "+" for more. The frame mounts the Bot's chat column and side panel. It
  mounts no top bar, rail, roster or Bot switcher.

### 5.4 Copy

Reuse the catalog keys the session pop-out uses ("Pop out to window", "Popped
out", "Focus popped-out window", "Return"). A key is added only where none fits.
A new key follows `website/docs/i18n-catalog.md` and the i18n gates.

### 5.5 What this touches on the Bot chat page

Two additions: the header button or chip, and the new row menu with its one
item. Both are the additions `website/AGENTS.md` reserves for an accepted RFC.
Nothing else on the page changes.

### 5.6 Mockups

Mockups, not the built UI. Each is main's real website (at
`0ad2db8e3c`) run with fake data, with the new controls added in the page by
copying the real session pop-out elements. Every image has a `-dark` twin in
`assets/bot-popout/`. The "Opening the conversation…" line in the side panel
comes from the fake data.

1. The Bot header with the new button and its tooltip.
   ![Header button](assets/bot-popout/mock-a-header-button-light.png)
2. The new Bot row menu with "Pop out to window".
   ![Row menu](assets/bot-popout/mock-b-row-menu-light.png)
3. While popped out, the header shows the "Popped out" chip.
   ![Popped out chip](assets/bot-popout/mock-c1-popped-out-chip-light.png)
4. While popped out, the row menu shows "Focus popped-out window".
   ![Focus popped-out window](assets/bot-popout/mock-c2-popped-out-menu-light.png)
5. The pop-out window: chat, side-panel tabs and "Return", no top bar or rail.
   ![Pop-out window](assets/bot-popout/mock-d-popout-window-light.png)
6. Today's session pop-out window beside the Bot one.
   ![Session and Bot pop-out](assets/bot-popout/mock-e-session-vs-bot-light.png)

The real screens they start from: the Bot page
([page](assets/bot-popout/real-bot-page-light.png),
[Bots list](assets/bot-popout/real-bot-roster-light.png)) and the session pop-out
([button](assets/bot-popout/real-session-button-light.png),
[row menu](assets/bot-popout/real-session-menu-light.png),
[window](assets/bot-popout/real-session-popout-light.png)).

## 6. Migration plan

One phase, one pull request, started only after this document is accepted.

Exit criteria:

- The header button and the row menu item open `/popout/bot?member=<id>`; a
  second press focuses the same window.
- While open, the header shows "Popped out" and the row menu shows "Focus
  popped-out window". Closing the window, or "Return", restores both.
- The window shows the chat and the side-panel tabs (Dashboard, Sessions, "+"),
  and no navigation or sessions sidebar.
- A blocked pop-up is reported the way the session pop-out reports it.

## 7. Testing plan

- Vitest for `botPopout.ts`: window name per Bot id, URL shape, dedupe, state
  after a close message, in the style of `test/artifactPopout.test.ts` and
  `test/terminalPopout.test.ts`.
- Vitest for the route: `/popout/bot?member=<id>` renders the frame with the tab
  strip and no global navigation; an unknown or missing id shows the not-found
  state.
- Vitest for the header and row menu: idle, popped-out, and focus states.
- Headless screenshots, desktop, light and dark, in the pull request.
- i18n gates and `docs-lint`.

## 8. Backward compatibility

Compatible. Nothing is removed or renamed. It adds a route, a small module, and
two controls. A `git revert` of the implementing pull request removes them.

## 9. Security considerations

The route is same-origin and loads the same dashboard bundle as the other
pop-outs, so it uses the same session and token. It adds no API route. The `member`
query value is an identifier checked against the Bot list, never used as a path
or markup. An owner-only control keeps its `OwnerOnly` guard inside the window.

## 10. Alternatives considered

- **Pop out the Bots area as a whole**
  ([#26375](https://github.com/kirodotdev/KiroCrew/issues/26375)). Useful, but it
  adds the roster and switching between Bots. A per-Bot window comes first and
  does not block it.
- **A Bot chat as a side panel, split pane or window**
  ([#35977](https://github.com/kirodotdev/KiroCrew/issues/35977)). A wider
  layout question. This RFC takes only the window case, for one Bot.
- **Open the Bot in a new browser tab.** Works today, but it is a full dashboard
  with all navigation, no "Popped out" state and no way back.
- **Reuse the chat pop-out on the standing thread.** The thread is a session, so
  it works, but the window would be a plain session, without the Bot's tabs.

## 11. Open questions

1. Does the window follow the Bot if it is renamed or removed in the main
   window? Proposed: a removed Bot shows the not-found state, a rename updates
   the title.
2. The window title: the Bot's name alone, or the name plus the app name?
   Proposed: the Bot's name, as a session window uses its title.
3. Should a pop-out restore after a browser restart, as chat pop-outs do when
   deep-linked? Proposed: same as chat, with no new behavior.
