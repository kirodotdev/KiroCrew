---
title: Keep the Bots roster open on every visit, with an opt-in switch kept per browser
summary: "Superseded 2026-12-21 by [#56353](https://github.com/kirodotdev/KiroCrew/issues/56353) (maintainer zezhexu). The switch it added (`KeepBotsRosterOpenSetting`, `mc-members-roster-keep-open`) and the switcher's \"Always keep it open\" are removed; `useMembersPageLayout.ts` keeps the roster pin itself in localStorage (`mc-members-roster-pinned`) and reads the old key once, then drops it. Shipped originally in [#45762](https://github.com/kirodotdev/KiroCrew/pull/45762)."
status: superseded
author: jingchaodev, with Kiro Crew
created: 2026-12-08
last-audited: 2026-12-09
audited-at: 90fc3c556f
doc-pr: 49007
implementation-prs: [45762]
tracking-issues: [45710]
supersedes: []
superseded-by: []
---

> **Superseded 2026-12-21** by [#56353](https://github.com/kirodotdev/KiroCrew/issues/56353), asked for by maintainer zezhexu: the switch and the switcher's "Always keep it open" are removed, and the roster's open state itself is kept per browser (localStorage `mc-members-roster-pinned`). A browser that had the switch on starts with the roster open, once.

# RFC: Keep the Bots roster open on every visit

**Status:** implemented. Maintainer iamwhatever accepted this design on 2026-12-09
by approving and merging this document's pull request,
[#49007](https://github.com/kirodotdev/KiroCrew/pull/49007), the design sign-off
that [#45710](https://github.com/kirodotdev/KiroCrew/issues/45710) (`tier:T3`)
waited for. [#45762](https://github.com/kirodotdev/KiroCrew/pull/45762) builds all
of it. Code read at main `90fc3c556f` with #45762 applied. Where this document and
the code differ, the code wins.

## 1. Summary

On the Bots page, opening a Bot's chat folds the roster column into the "Switch
bot" chip in the thread header. "Show the full roster" in that chip pins the
column back, for the current tab only. This RFC adds one switch, Settings >
Display > Sidebar > "Keep the roster open on the Bots page". It is off by
default and kept in this browser. While it is on, every visit to the Bots page
at desktop width opens with the roster pinned beside the chat. While it is off,
the chip offers a small "Always keep it open" under "Show the full roster", and
that link turns the switch on and pins the roster at once. A person who leaves
the switch off sees no change.

## 2. Problem

- [#29894](https://github.com/kirodotdev/KiroCrew/issues/29894) (2026-11-04) and
  [#30804](https://github.com/kirodotdev/KiroCrew/issues/30804) (2026-11-05)
  asked that "Show the full roster" be remembered. #29894 found the roster
  folded again after a trip to Sessions, and asked for it to be kept like the
  side panel's open state, or for a pin option. #30804 asked for it to last "at
  least across page navigation (ideally across reloads too)", in local storage
  or a dashboard setting.
- [#25428](https://github.com/kirodotdev/KiroCrew/pull/25428) fixed the page
  change. It moved the pin from React state to sessionStorage under
  `mc-members-roster-pinned` (`ROSTER_PINNED_KEY` in
  `website/src/pages/members/useMembersPageLayout.ts`, read when the page mounts
  and written by `setRosterPin`). bolichen97 then closed both issues as done on
  main.
- sessionStorage lasts as long as one tab. A new tab or window, and a restart of
  the browser or the desktop app, opens the Bots page with the roster folded. On
  desktop, once a chat is open, the roster column is the only way to the team
  headers, the star, the filters and the sort (the comment above `rosterPinned`
  in `useMembersPageLayout.ts`). So a person who wants the roster all the time
  clicks "Show the full roster" each time they open Kiro Crew. #45710 asks for a
  way to choose it once.

## 3. The per-tab default from #25428, which this keeps

#25428 chose the per-tab pin on purpose. Its description says: "No new setting.
The choice is kept per tab only. A new tab or window still opens with the roster
folded". It calls the per-tab pin the choice that "fixes the reset without
making the pin a lasting preference", and it keeps the folded roster as the
desktop default.

This RFC keeps that default:

- With the switch off, "Show the full roster" reads and writes
  `mc-members-roster-pinned` exactly as on main, and a new tab opens folded.
- A pin still does not become a lasting preference. A lasting roster is a
  separate choice that the person makes once, in the switch or with the link.
- The phone layout does not change.

## 4. Design

| Part | Behaviour with #45762 |
|---|---|
| Switch | "Keep the roster open on the Bots page" in Settings > Display > Sidebar, after "Show Discover in the sidebar" (`KeepBotsRosterOpenSetting.tsx`, mounted in `DisplayPanel.tsx`). Off by default. Kept in localStorage under `mc-members-roster-keep-open` (`rosterKeepOpen.ts`), through `usePersistedBool`. |
| Mount | The roster starts pinned when this tab pinned it, or when the switch is on and the page is not in the phone layout (the `rosterPinned` state in `useMembersPageLayout.ts`). |
| Close | The roster header's close folds the roster for this visit. The next visit opens it again. |
| Link | While the switch is off, the chip's list draws "Always keep it open" right under "Show the full roster" (`crewmate-switcher-keep-roster-open` in `CrewmateSwitcher.tsx`). The header passes its `onKeepRosterOpen` only while the switch is off (`MembersPageThreadHeader.tsx`). A press calls `turnOnKeepRosterOpen` in `useMembersPageLayout.ts`: the switch goes on through the same hook as Settings, and the roster pins now. |
| Phone | Below the `md` breakpoint the switch does nothing. The roster there is a drawer, and a pin at mount would draw the roster as the whole page on the landing's first frame. |
| Search | Search Everywhere and `find_ui` find the switch (`settingsKeywords.ts`, `settingsExtract.ts` and the generated registries). |

The link comes from the maintainer review of #45762 by iamwhatever on
2026-12-07. A person who wants the roster on every visit clicks "Show the full
roster" when they think of it, and may never look in Settings. The link writes
the same key as the Settings switch, so the two always agree. Settings is where
the person turns it off.

## 5. Why opt-in

A pinned roster takes width from the chat. Some people pin it to reach a filter
or a team header once, then fold it. If every pin lasted, each of their new tabs
would open with a roster they did not ask for, which is the change #25428
declined to make. A switch that is off by default changes nothing for them, and
the person who wants the roster all the time turns it on once.

## 6. Why per browser

- The right choice depends on the screen. The roster fits beside the chat on a
  wide monitor and crowds it on a laptop, and one person can open the same crew
  on both.
- The maintainer decision
  [the Discover sidebar row can be turned off in each browser](../decisions/2026-11-24-the-discover-sidebar-row-can-be-turned-off-in-each-browser.md)
  keeps a switch per browser when it changes the layout of one surface. Task
  Runner and Channels are saved for the whole crew because off also takes their
  page out of Search Everywhere. This switch changes only how one page is laid
  out, so it is kept per browser, as "Show Discover in the sidebar" beside it and
  "Show search in the top bar" (`mc-topbar-search` in `GeneralSettings.tsx`)
  are.
- It needs no backend change. The page reads it synchronously when it mounts,
  so the first frame already draws the pinned roster
  (`MembersPage.firstPaint.test.tsx` in #45762).
- Like `mc-topbar-search` and the page's own `mc-members-panel-open`, the key is
  not in the host backup of browser settings (`DURABLE_PREF_KEYS` in
  `website/src/lib/uiPrefsKeys.ts`). A new browser profile starts with the
  switch off.

## 7. Exit criteria

#45762 is the only phase. It is done when these hold:

- With the switch on, a visit opens with the roster pinned. Its close folds it
  for that visit. The next visit in the same tab, and a visit in a new tab with
  empty sessionStorage, open it pinned again (`MembersPage.sidePanel.test.tsx`).
- With the switch on, the desktop landing's first frame draws the roster column.
  A phone landing draws no roster page, with the switch off or on
  (`MembersPage.firstPaint.test.tsx`).
- "Always keep it open" stores the switch as on, pins the roster at once, and a
  new tab opens pinned. With the switch on, the chip's list has no link
  (`MembersPage.sidePanel.test.tsx`, `CrewmateSwitcher.test.tsx`).
- With the switch off, a new tab opens folded, as on main.

## 8. Backward compatibility

Compatible. The switch is off by default, and with it off the pin is read and
written exactly as on main. The change adds one localStorage key, one Settings
row and one link. A `git revert` of #45762 removes all three, and a key left in
a browser is then read by nothing.

## 9. Security considerations

None. The switch is one boolean in this browser's localStorage. The dashboard
does not send it to the gateway.

## 10. Alternatives considered

- **Make every pin last.** Keep `mc-members-roster-pinned` in localStorage, as
  the local patch in #29894 did. Not chosen: it ends the folded default that
  #25428 kept, for everyone who pins once.
- **A crew-wide setting in `config.json`.** Not chosen: the right choice depends
  on the screen, and the decision in section 6 keeps such layout switches per
  browser.
- **The switch in Settings only.** Not chosen after the review of #45762: a
  person who wants it may never find it there.
- **A link that opens Settings.** Not chosen: one press turns the switch on where
  the need shows up, and Settings stays the place to turn it off.

## 11. Open questions

None.
