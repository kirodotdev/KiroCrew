---
title: Conductor mode Milestones list in time order, with a sort menu and a search
summary: "The Milestones list on Board > Status keeps open milestones in dispatch order and lists finished ones newest first, with a sort menu and a search. On main since [#50271](https://github.com/kirodotdev/KiroCrew/pull/50271)."
status: implemented
author: SimonePomata, with Kiro Crew
created: 2026-12-12
last-audited: 2026-12-16
audited-at: 688661eb
doc-pr: 51586
implementation-prs: [50271]
tracking-issues: [50123]
supersedes: []
superseded-by: []
---

# RFC: Conductor Mode Milestones Sort and Search

**Status:** implemented. [#50271](https://github.com/kirodotdev/KiroCrew/pull/50271)
builds all of it, and it is on main as `d174b0c6e2`
(`website/src/pages/chat/command-center/ConductorModeCrewPanel.tsx`). Code read at main `688661eb` and at #50271 head
`2132cd3a05`. Where this document and the code differ, the code wins.

## Summary

The Milestones list on Board > Status gets a new default order: open milestones
stay in dispatch order, done and dropped milestones are listed newest finished
first. Every order compares parsed instants. A sort icon next to the Milestones
heading offers seven orders, kept per browser. From six milestones up, the
Workers tab's search box filters the list by title, summary or PR number, and
the heading reads "Milestones · N of M shown" while a query is typed. The Recap
and the Overview still read every milestone.

## Motivation

### Current state

- `ConductorModeCrewPanel` in
  `website/src/pages/chat/command-center/ConductorModeCrewPanel.tsx` orders
  every milestone by `created_at`, the dispatch time, and the Done and Dropped
  folds keep that order.
- It compares the stamps as text. The ledger writes each stamp in the writing
  host's own offset (`_now_iso` in `src/kiro_crew/work_ledger_records.py`), so
  two offsets on one board (a remote crew, a DST change) misorder:
  `10:00+02:00` (08:00Z) lands after `09:30+00:00`. The server's
  `list_work_items` in `work_ledger_store.py` already sorts by parsed instant.
- A done row shows only its duration ("7m") on the right, never when it
  finished.
- There is no search.

### Problems

On a long run the done fold is most of the list (144 of 151 on the run that
prompted this). Milestones dispatched seconds apart finish in any order, so the
fold reads as random, the work that finished last sits mid-list, and the
duration number on each row gives no hint of finish time. The example from
#50123, shown in this order:

| Row | Started | Finished | Shown |
|---|---|---|---|
| Vision doc | 22:23:08 | 22:29:59 | 7m |
| CI guardrails | 22:23:27 | 22:34:51 | 11m |
| Market research | 22:23:37 | 22:39:39 | 16m |
| Plan review | 22:23:46 | 22:27:34 | 4m |

Plan review finished first and is listed last. Finding one milestone among 140
means scrolling.

## Goals

- A person checking a run sees what finished last at the top of the done fold.
- Open work keeps the plan's order.
- One milestone can be found without scrolling.
- Mixed offsets order by their instant.

## Non-goals

- Changing what a row's right column shows.
- Changing the server's item order or the board API.
- Changing Needs your input, the Overview or the Recap.

## Design

### New default order

The default is "Open by start, done by finish". Open milestones stay in
dispatch order, as on main. Done and dropped milestones sort by `closed_at`,
newest first, falling back to the last report and then the dispatch time. The
sort is stable, so ties keep dispatch order. All stamps go through `Date.parse`
(`sortMilestones` and `milestonesByDispatch`).

![The Done fold, newest finished first, under the default order](assets/conductor-milestones-default.png)

### Sort menu: seven options

An icon next to the Milestones heading opens Sort milestones, shown from two
milestones up. The choice is kept per browser under
`mc-conductor-milestones-sort` (`readMilestoneSort`), and an unknown value
reads as the default. The icon takes the accent while a non-default sort is on.

| Option | What it answers |
|---|---|
| Open by start, done by finish (default) | What is next in the plan, and what just finished |
| Started (Oldest) | The plan's order across every group, which is main's order today |
| Started (Newest) | What the conductor dispatched last |
| Updated (Newest) | What moved last, open or closed |
| Updated (Oldest) | Which open milestone has been quiet the longest |
| A → Z, Z → A | Find a milestone by name without typing |

Why seven: the six direction rows are the first six rows of the session list's
Sort by (Updated, Created, Name, each both ways, `SORT_OPTIONS` in
`website/src/pages/chat-sidebar/SearchDock.tsx`), with Created called Started.
Someone who knows that menu knows this one. The default is the one composite
order, the same way the session list ends with its own composite "running
first" row. The menu reuses `FilterMenuContent` and `DropdownMenuRadioItem`, so
the cost is seven catalog keys per locale and one `switch` in `sortMilestones`.
The menu is closed until clicked, so it takes one icon of space.

The menu has more options than the Workers tab's three-option switch
(`default`, `newest`, `oldest`, #51277, `CREW_WORKER_SORTS` in
`CrewWorkerList.tsx`) because milestones mix open and closed items with
several stamps (start, close, last report) and people need each of those
orders, while workers are one list ordered by one stamp.

What three options (Default, Recently updated, Name) would lose:

- Started (Oldest). With the new default, this is the only way back to main's
  dispatch order for the done fold. Dropping it means the new default has no
  way out.
- Updated (Oldest). The stalest open milestone is the one a person checking a
  stuck run looks for first.
- Started (Newest) and Z → A. These two are the weakest. They mainly keep each
  pair symmetric, like the session list.

If a maintainer wants fewer, the smallest set that keeps those uses is five:
the default, Started (Oldest), Updated (Newest), Updated (Oldest) and A → Z.
That cut is two entries out of `MILESTONE_SORTS` and their catalog keys, with no
other code change.

### Search and the "N of M shown" count

From six milestones up (`CREW_WORKER_SEARCH_MIN`, the Workers tab's threshold)
the Workers tab's `CrewWorkerSearch` box sits under the heading. It matches
title, summary or PR number: "62" anywhere in the number, "#62" from its first
digit (`searchMilestones`). Starting a search opens both folds so every match is
on screen. The person's own fold choice comes back when the box is cleared.
"No milestone matches." shows when nothing does. The query is kept per chat for
the tab (`milestoneQueryKey`), like the Workers query.

While the box holds a query, the heading reads "Milestones · N of M shown"
(matching rows, of every milestone). With no query it keeps the done count
("Milestones · 144 of 151"). The word "shown" tells the two apart, and they
never sit on screen together. This count came from iamwhatever's triage note on
#50271.

![A search for "doc": the heading reads 2 of 12 shown and the Done fold is open](assets/conductor-milestones-search.png)

### What does not change

Sort and search change only the rows on screen and, during a search, the
heading count. The Recap, the Overview, Needs your input, the hidden-row
handling and the done count still read every milestone. The server order and
the board API are unchanged.

## Exit criteria

1. Under the default, the done fold lists the newest `closed_at` first and the
   open list keeps dispatch order (`ConductorModeCrewPanel.milestones-sort.test.tsx`).
2. Stamps at mixed offsets order by instant (`ConductorModeCrewPanel.test.ts`,
   `milestonesByDispatch`).
3. Each of the seven sorts orders the open list and both folds as specified, and
   the choice survives a remount (same files).
4. A search narrows the rows, opens the folds, shows "N of M shown", and leaves
   the Recap unchanged (`ConductorModeCrewPanel.milestones-sort.test.tsx`).

## Backward compatibility

The default order of open milestones is unchanged. The done fold is reordered,
and every row stays. One new browser value is stored, and removing the menu
later leaves it unread. A `git revert` undoes all of it. The shared Workers
search takes only optional parameters with defaults. Its case fold now ignores
the browser locale, so in a Turkish-locale browser "ci" also finds "CI" there.

## Security considerations

None. The change is client-side, reads the same board response, and adds no
request.

## Alternatives considered

- Only flip the done fold to newest finished first. Smaller, but one fixed order
  and still no search.
- Three sort options (Default, Recently updated, Name), as suggested in triage.
  See "What three options would lose" above.
- Show the finish time on each done row. It changes the row's right column for
  every run and still leaves the fold in dispatch order.

## Open questions

None blocking. The one product choice for a maintainer is the size of the menu:
seven as built, or the five-option cut above.
