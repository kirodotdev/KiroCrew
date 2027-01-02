---
title: Container types for the dashboard layout
summary: "Nothing built; it changes no code. Answers [#63432](https://github.com/kirodotdev/KiroCrew/issues/63432). Verified at `e2e809e628`: the chat, side panel, sessions list and terminal each pick their own corner, shadow and gap, the header and rail draw lines, and the side panel is drawn over the chat in a narrow window. Proposes one table of container types with a 4px gap, 10px corners, shadows only on floating things, a theme-colored canvas, narrowing rules that keep the chat as the main view (desktop layout down to 480px on a fine pointer), an opt-in app frame flag and two theme pack hooks. Needs acceptance because it adds a manifest field, extends the theme pack allowlist and changes visual defaults."
status: draft
author: molladair, with Kiro Crew
created: 2026-12-31
last-audited: 2026-12-31
audited-at: e2e809e628
doc-pr: 0
implementation-prs: []
tracking-issues: [63432]
supersedes: []
superseded-by: []
---

# RFC: Container types for the dashboard layout

**Status:** draft. Nothing in this PR is built; it changes no code. Answers
[#63432](https://github.com/kirodotdev/KiroCrew/issues/63432). It needs an RFC
because it adds an app manifest field, extends the theme pack allowlist and changes
visual defaults (`CONTRIBUTING.md`, large changes). Read at main `e2e809e628`. A
working branch, `molladair/containers-cleanup`, is the evidence for the numbers
below; the code PR follows once this is accepted.

## 1. Summary

The dashboard gets one small set of **container types**. A container is a box filled with the theme's card color
(`--card`, white in Kiro light) with a 1px edge. It holds one thing you work on, or one list, or one thing that
floats. Everything else sits flat on the app background. Every type has a fixed
corner, shadow, gap and narrowing behaviour, so a new page picks a type from a table
instead of inventing a look.

## 2. Problem

Today the boxes disagree (screenshots in section 5.9):

- The chat, the side panel, the sessions list and the terminal each choose their
  own corner (16px with our tokens), shadow (`shadow-sm`) and gap (8px, or 0).
- The header has a line under it and the rail has a line beside it, so the chrome
  adds edges next to every box.
- Menus use `shadow-lg` in some files and `shadow-xl` in others. Dialogs use
  `shadow-2xl`. No rule says which surface gets which, and bare `shadow`,
  `shadow-xl` and `shadow-2xl` are Tailwind's fixed values: a theme pack cannot
  set them.
- Below about 760px the side panel is drawn over the chat. The person cannot see
  the chat they are working in.
- An app page gets no frame at all, so each app draws its own padding and
  background.

## 3. Goals

- One rule for what a box is, in a table a contributor can read in a minute.
- The chat is always the main view. Nothing covers it at any width the desktop
  layout uses.
- A shadow means "this floats above the layout", and only that.
- Theme packs and apps know which edges are theirs to change.
- Guidance and a review owner, so the table does not drift.

## 4. Non-goals

- The Bots list and the Bot page. They are in the same family but the Bot chat page
  changes only with its own accepted RFC (`website/AGENTS.md`). A separate RFC.
- Board view of sessions and heavy folder lists. Later, as a follow-up: the board's
  container type is still open.
- New colours, fonts or icon changes. Tokens only.
- The phone layout for touch-first devices. It stays as it is.

## 5. Design

### 5.1 The types

`g` is the one gap, **4px**, on the 4px grid. Corners are 10px for containers and
6px for menus and popovers. Inside any container the token `--bg` reads as `--card`,
so no band of canvas color shows inside a container.

| Type | Holds | Fill | Edge | Corner | Shadow |
|---|---|---|---|---|---|
| Canvas | Everything below | `--app-bg` | none | 0 | none |
| Chrome (flat) | Top header, nav rail | `--app-bg` | none, ever | 0 | none |
| Fixed nav (flat) | A page's own section list that never closes | `--app-bg` | none | 0 | none |
| Work container | One thing you work on, whole: a session (header, transcript, composer, side panel) | `--card` | 1px `--border` | 10px | none |
| Pane (child of Work) | A view tied to that one thing: the side panel | inherits | one 1px line to the chat | 0 | none |
| List container | A standalone list you pick from: the sessions list | `--card` | 1px | 10px | none |
| Dock | A tool for the whole window: the bottom terminal | own fill or `--card` | 1px, four sides | 10px | none |
| Floating | Menus, popovers, tooltips, dialogs, toasts, flyouts, drawers | `--card` | 1px | 6px menus, 10px dialogs | level 2 or 3 |
| App surface | A full-page app | the app's own | none from the host | 0 | none |
| Page (flat) | A shell page's content area: Settings, Schedule | `--app-bg` | none | 0 | none |
| Card (on a Page) | One group of controls on a flat Page | `--card` | 1px | 10px | none |

### 5.2 How types sit together

- Order from the left: rail, then a list container or fixed nav, then a work
  container, page or app surface. The header spans the top.
- Window edges get `g` too, except Chrome, which touches them.
- A Pane is the only type that **joins** another: it shares the work container's
  border and corner and is split from the chat by one 1px line.
- Nothing nests a container in a container. Inside a work container, grouping uses
  lines and spacing. Cards live only on a flat Page.
- A Dock spans the canvas right of the rail, under both the list and the work
  container, and pushes them up when it opens.
- Chrome has no lines: none under the header, none beside the rail. The tight gap
  is the only separator.

### 5.3 Shadow levels

Only levels 2 and 3 get a shadow.

| Level | Who | Shadow |
|---|---|---|
| 0 flat | Canvas, Chrome, Fixed nav, Page, App surface | none |
| 1 docked | Work, List, Dock, Card; Pane by inheritance | none, the border is the edge |
| 2 anchored float | menus, popovers, selects, tooltips, the folded-list flyout | `--shadow-md` |
| 3 detached float | dialogs, sheets, drawers, toasts, the focus-mode rail peek | `--shadow-float` |

The border carries the edge at every level, so dark mode never depends on a
shadow. `shadow-xl`, `shadow-2xl` and bare `shadow` stop being used for
elevation and map to the level 2 and 3 tokens, so theme packs and dark mode reach
every lifted surface. This drops the DAE card `shadow-sm` for docked boxes on
purpose: boxes sit side by side all day, and a shadow should mean "on top".

### 5.4 Light canvas

A new shell token `--app-bg`, the theme's canvas color: `#f2f1f4` in the kiro-light
theme, the existing `--bg` in every other theme. The container fill stays the theme's
card color, `--card` (white in Kiro light). The default light look
changes from a white page to a light grey canvas with containers in the theme's card color.

### 5.5 Narrowing

`C` is the work container's width: window minus rail, gaps and the list (260 + `g`)
while it is docked.

1. **Panel width.** Default 40% of `C`, kept between 320 and 560. A person can
   always drag it, to at most 75% of `C`. Dragging under 160 closes it, and opening
   it again restores the last width.
2. **The chat keeps at least 480.** The panel gives way first, down to 320.
3. **Then the list folds** to its rail button and hover flyout, when `C` is under
   800 with the panel open, or under 480 with it closed. It comes back when there
   is room, unless the person set it by hand.
4. **Then one view.** Under `C` 720 the box shows one thing. The chat is always the
   default. A switch in the header, **Chat | Side panel | Sessions**, shows the
   panel or the list in its place. It is never an overlay and never a stack.
   Narrowing the window never changes the view to the panel. Only a person opening
   the panel while already in one view does. Widening goes back to chat and panel
   side by side.
5. **Down to 480px on a fine pointer.** A mouse or trackpad keeps the desktop
   layout (rail, containers, folding, the switch) from 480px up. Touch-first
   devices and anything under 480px keep today's phone layout. Today the phone
   layout starts at 768px for everyone.

Examples (rail 58, `g` 4, list shown, panel open):

| Window | C | Panel | Chat | State |
|---|---|---|---|---|
| 1800 | 1470 | 560 | 910 | full |
| 1440 | 1110 | 444 | 666 | full |
| 1200 | 870 | 348 | 522 | full |
| 800 | 734 | 320 | 414 | list folded |
| 780 | 714 | none | 714 | one view |

### 5.6 Terminal dock

The bottom terminal is a Dock: a box of its own, outlined on all four sides, `g`
from the window edge and from what sits above it. It spans the canvas under the
list and the work container. Height drags between 120 and 60% of the area
(default 200). Its fill (own colour or `--card`) is an open question.

### 5.7 Settings

Settings is a flat Page. The section nav is a Fixed nav on the app background. Each
group is a heading above a Card (`--card` fill, 1px, 10px, 16px between cards). Under 720px
the nav becomes a dropdown at the top.

### 5.8 Apps and theme packs

- **App frame flag.** A new optional manifest field `ui.pages[].frame`:
  `"container"` or `"none"`. A manifest without it means `"none"`, so existing apps
  look exactly as they do today. With `"container"` the host draws the work
  container frame around the page (`--card` fill, 1px border, 10px corner, `g`
  gap, clipped corners, `--bg` reads as `--card` inside). The app scaffold, the
  getting-started guide and the examples ship `"container"`; an app opts out with
  `"none"` for a full-bleed page.
- **Theme pack hooks.** The pack CSS class allowlist (`hooks/themeCss.ts`) gains
  `rail` and `chat-box`, so a pack can restyle the rail and the chat box. A pack
  can restyle Chrome and the composer. It cannot add or remove an edge on a
  container.

### 5.9 Evidence

Real UI, the same demo data, `origin/main` (before) and the branch (after). Light,
1440 wide, session with the side panel open:

| Before | After |
|---|---|
| ![Before, light, 1440](assets/containers/before-light-1440-chat-panel.png) | ![After, light, 1440](assets/containers/after-light-1440-chat-panel.png) |

Dark, 1440:

| Before | After |
|---|---|
| ![Before, dark, 1440](assets/containers/before-dark-1440-chat-panel.png) | ![After, dark, 1440](assets/containers/after-dark-1440-chat-panel.png) |

About 900 wide, light and dark. Before, the panel is drawn over the chat; after, the
list has folded and the chat keeps its width:

| Before, light | After, light |
|---|---|
| ![Before, light, 900](assets/containers/before-light-900-chat-panel.png) | ![After, light, 900](assets/containers/after-light-900-chat-panel.png) |

| Before, dark | After, dark |
|---|---|
| ![Before, dark, 900](assets/containers/before-dark-900-chat-panel.png) | ![After, dark, 900](assets/containers/after-dark-900-chat-panel.png) |

One view, 700 wide, mouse. Before is the phone layout. After keeps the desktop
layout and shows the Chat | Side panel | Sessions switch:

| Before | After |
|---|---|
| ![Before, 700](assets/containers/before-light-700-chat-panel.png) | ![After, 700](assets/containers/after-light-700-chat-panel.png) |

Terminal dock and Settings, light, 1440:

| Before | After |
|---|---|
| ![Before, terminal](assets/containers/before-light-1440-terminal.png) | ![After, terminal](assets/containers/after-light-1440-terminal.png) |
| ![Before, Settings](assets/containers/before-light-1440-settings.png) | ![After, Settings](assets/containers/after-light-1440-settings.png) |

## 6. Guidance and enforcement

- The type table lives in `website/docs/page-layout.md`. `website/docs/theming-contract.md`
  and `website/docs/narrow-viewport.md` link to it for corners, shadows and the
  narrowing rules.
- `website/AGENTS.md` gets one rule: use a type from the table; a new type needs an
  RFC or an issue the design team approves.
- `.github/CODEOWNERS` assigns the table's file to `@kirodotdev/sync-team-kiro-crew-ux`,
  so a change to the table needs the design team's review.

## 7. Migration plan

1. This RFC, accepted.
2. One code PR, opened as a draft: tokens (`--g`, `--container-radius`, `--app-bg`),
   the work container and list containers, the dock, flat chrome and Settings, the
   narrowing and the switch, the fine-pointer layout, the shadow mapping, the app
   frame flag with its scaffold and docs, the two theme hooks, and the guidance
   and CODEOWNERS lines.
3. Later, separate: the Bots list and Bot page (own RFC), then Board view.

## 8. Testing plan

- Unit tests for the width rules (panel width, fold points, one-view point, the
  fine-pointer breakpoint) and the one-view switch behaviour.
- A test that the manifest accepts `ui.pages[].frame` and rejects other values.
- Real-UI checks at 1440, 1100, 900, 760, 700, 600, 500 and 470 wide, with a mouse
  profile, and at 700 with a touch profile; light and dark.

## 9. Backward compatibility

- Apps: unchanged. `frame` is optional and means `"none"` when absent.
- Theme packs: the allowlist only grows. A pack that styles the old chrome edges
  sees the new flat chrome.
- Defaults change: the light canvas, the 4px gap, the 10px corner, no chrome lines,
  no shadow on docked boxes, and the desktop layout down to 480px on a fine pointer.
  These are visible to every user of the light theme. A person can still pick
  another theme.
- Storage and APIs: no change.

## 10. Alternatives considered

- **Fix each page on its own.** Cheapest now, but it keeps today's drift and gives
  reviewers no table to point at.
- **Keep the 8px gap and 16px corners.** Fewer visible changes, but the DAE theme
  asks for 10px corners and a 4px grid, and lines between boxes then do the work
  the gap should do.
- **Overlay the panel on the chat below a width** (today). Fits more at once, but
  it hides the thing the person is working in.
- **Slide the panel over the chat with a handle.** Same hiding, plus an extra
  control to learn.
- **Shadow on every box** (the DAE card `shadow-sm`). Reads as "everything floats".

## 11. Open questions

1. **Terminal fill:** its own colour or the card color (`--card`). Both are in the preview.
2. **Radius:** the branch moves from 16px to the DAE 10px. Confirm.
3. **Board view:** list container, work container or page. Decided later.
4. **Narrow top bar:** at 480 to 700 wide the top bar items clip (see the 700px
   screenshot). The code PR leaves it; a follow-up fixes it.
