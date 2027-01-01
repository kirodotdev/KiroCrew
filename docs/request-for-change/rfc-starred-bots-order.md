---
title: Starred Bots first in the Bots panel, in the left dock's order, reorderable
summary: "Answers [#36088](https://github.com/kirodotdev/KiroCrew/issues/36088) (`tier:T3`, parked). Accepted 2026-12-11 by maintainer iamwhatever, who approved and merged [#48976](https://github.com/kirodotdev/KiroCrew/pull/48976). Shipped in [#36966](https://github.com/kirodotdev/KiroCrew/pull/36966); verified at `23d03e971a` with it applied: the Bots panel lists the starred Bots first under both sorts, in the left dock's `star_order` (`starredFirst` in `pages/members/rosterStarOrder.tsx`, over `dockMateOrder` in `lib/dockMates.ts`), under a Starred label (`StarredRowsLabel`), and a drag or Alt+ArrowUp / Alt+ArrowDown moves a starred row through the dock's write path (`useStarOrderReorder` in `hooks/useStarOrderReorder.ts`). With no starred Bot, both sorts list what `sortRoster` in `pages/members/rosterFilter.ts` lists. [crew-mode](../system-specs/modules/crew-mode.md) owns the shipped behaviour."
status: implemented
author: jingchaodev, with Kiro Crew
created: 2026-12-08
last-audited: 2026-12-11
audited-at: 23d03e971a
doc-pr: 48976
implementation-prs: [36966]
tracking-issues: [36088]
supersedes: []
superseded-by: []
---

# RFC: Starred Bots first in the Bots panel

**Status:** implemented. Maintainer iamwhatever accepted this design on 2026-12-11
by approving and merging this document's pull request,
[#48976](https://github.com/kirodotdev/KiroCrew/pull/48976), the design sign-off
that [#36088](https://github.com/kirodotdev/KiroCrew/issues/36088) (`tier:T3`)
waited for. [#36966](https://github.com/kirodotdev/KiroCrew/pull/36966) builds all
of it. Code read at main `23d03e971a` with #36966 applied. Where this document and
the code differ, the code wins.

## Summary

In the Bots panel, the Bots a person starred come first under both the Recent
and the Name sort, in the order of the left dock's Bots group (`star_order`). A
small Starred label heads those rows. The other Bots follow in the chosen sort,
as on main. A person moves a starred row by dragging it, on a screen of the `md`
width or wider, or with Alt+ArrowUp / Alt+ArrowDown. Each move writes
`star_order` through the dock's own write path, so the dock and the panel show
one order. With no starred Bot, both sorts list what main lists.

## Motivation

### Current state

- The panel sorts by Recent, newest message first, or by Name (`MemberSort` and
  `sortRoster` in `website/src/pages/members/rosterFilter.ts`). The star plays
  no part in either order. The panel holds that order between refetches
  (`orderedMembers` in `website/src/pages/members/MembersPageRoster.tsx`).
- A star (`starMutation` in `MembersPageRoster.tsx`) adds the Bot to the
  Starred filter and to the left dock's Bots group.
- The dock lists the starred Bots by `star_order` (`dockMateOrder` in
  `website/src/lib/dockMates.ts`): the order the person drags dock rows into,
  stored on the server beside the star
  ([#28789](https://github.com/kirodotdev/KiroCrew/issues/28789)). The dock
  made the star its only switch, so that no second pin has to be kept in step
  with it (the header comment of `dockMates.ts`). A dock drag renumbers every
  starred row (`starOrderWrites` in `dockMates.ts`) and writes each one with
  `PUT /api/agents/{name}` (the `reorder` mutation in
  `website/src/shell/nav/matesDock.tsx`).

### Problems

[#36088](https://github.com/kirodotdev/KiroCrew/issues/36088) names two:

1. A Bot someone works through all day cannot stay at the top. Under Recent it
   drops as soon as other Bots get messages. Under Name it sits wherever its
   name falls.
2. The panel has no order of the person's own, and it lists the same starred
   Bots in a different order from the dock.

## Goals

- Starred Bots lead the panel, in the dock's order, under both sorts.
- One stored order for both lists: a move in either list shows in the other.
- A move by pointer and by keyboard.
- No change for a person with no starred Bot.

## Non-goals

- A new pin control or stored field. The star is the pin, and the order is
  `star_order`.
- Moving unstarred Bots. They keep the chosen sort.
- Dragging on a phone. The phone shows the same order, as the dock's phone tiles
  do.
- Any backend change.

## Design

### Order

`starredFirst` (`website/src/pages/members/rosterStarOrder.tsx`) draws
`dockMateOrder(roster)` first, then the unstarred rows of the held order. A
`star_order` of 0 means the Bot was starred after the last move. Those rows come
after every placed row, as in the dock, so a new star lands last among the
starred rows. An unstar puts the Bot back in its held place, and no other row
moves. In a team grouping, each group's starred rows lead that group. The page's
other readers of the panel's order follow it: the switcher's list, a team's view
and dialog, and the landing's tie-break between Bots with equal recency.

### Why starred first under both sorts

A star says that the person uses this Bot most. That holds whatever they sort
by:

- With starred first under Recent only, a person who picks Name would still
  have to find their most used Bots wherever their names fall.
- The dock shows the starred Bots in `star_order` whatever the panel's sort is.
  One rule in both lists is one order to learn.
- The Sessions sidebar already draws its pinned rows, in the person's own
  order, ahead of the rows it sorts, with a quiet divider between the two
  (`PinnedSessionDivider` in `website/src/pages/chat-sidebar/chrome.tsx`).

The cost is that under Name the top of the list is no longer alphabetical. A
small Starred label heads the starred rows of each group (`StarredRowsLabel`),
so the list says why, as a maintainer asked in the review of #36966. The label is
the Starred filter's own word (`pages.membersPage.filter_starred`), so it adds no
string and names one thing in every language. It shows under both sorts. The
Starred filter lists only starred rows, so it draws no label, and with no
listed starred Bot there is none.

### Reorder

- Drag: on a screen of the `md` width or wider, a starred row drags among the
  starred rows of its own group (`StarredReorder`, `useStarredRowDrag`). An
  accent line marks where it lands. A drop on another group's row writes
  nothing. A phone offers no drag.
- Keyboard: Alt+ArrowUp / Alt+ArrowDown on a focused starred row moves it one
  place among the starred rows the list shows (`useRosterStarOrder().step`).
  Focus stays on the row. These are the keys the Sessions sidebar's pinned rows
  move with (`keyboardMovable` in `website/src/pages/chat-sidebar/SessionRow.tsx`).
- Save: both moves call `move` of `useStarOrderReorder`
  (`website/src/hooks/useStarOrderReorder.ts`), and so does the dock's drag. It
  renumbers the whole starred list with `starOrderWrites`, patches the roster
  cache, writes each row with `PUT /api/agents/{name}` one at a time, and
  re-reads the roster when it settles. A move from either list is refused while
  a reorder from either list is saving. A failed move shows the dock's notice,
  "Couldn't save the new order of your bots." (`components.matesDock.reorder_failed`),
  and the order the server kept.

## Exit criteria

#36966 is done when its tests show:

1. Under Recent and Name, the panel's first rows are the starred Bots in the
   dock's order, with a never-placed starred Bot after the placed ones
   (`MembersPage.starOrder.test.tsx`).
2. Alt+ArrowDown renumbers every starred row through the dock's writes, and the
   dock shows the same order after the re-read. A drop takes the target row's
   place (same file).
3. A move from one list is refused while a move from the other list is saving
   (`useStarOrderReorder.test.tsx`).
4. A failed move shows the notice and the order the server kept
   (`MembersPage.starOrder.test.tsx`).
5. A Starred label heads the starred rows under both sorts and in each team
   group, and there is none under the Starred filter or with no star (same
   file).
6. With every Bot starred, another Bot's roster frame still renders only that
   Bot's row (`membersRosterFrames.test.tsx`).

## Backward compatibility

Compatible. No stored field, route or setting changes. `star_order` and its
writes are the ones the dock makes on main. With no starred Bot,
`dockMateOrder` returns no row, so `starredFirst` returns the held order and
both sorts list what main lists.

## Security considerations

None. The panel writes only `star_order`, through the route the dock already
writes it with.

## Alternatives considered

- A separate pin beside the star. The dock chose the star as its only switch
  (the header comment of `dockMates.ts`), and two controls for one idea would
  drift apart.
- A third sort, Custom. It adds a menu entry, and the starred Bots would still
  not lead under Recent or Name.
- Starred first under Recent only. Under Name the most used Bots would still
  sit wherever their names fall, and the dock and the panel would still differ
  under Name.
- A bare divider below the starred rows instead of a label above them. A line
  alone does not say what the rows above it are. The label names them with the
  filter's word.

## Open questions

None blocking. The one product choice for a maintainer is the one in "Why
starred first under both sorts".
