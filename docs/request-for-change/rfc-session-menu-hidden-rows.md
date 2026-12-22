---
title: "Session menu rows: let a person hide the rows they never use"
summary: "Nothing built; it changes no code. Answers [#49144](https://github.com/kirodotdev/KiroCrew/issues/49144) (`tier:T3`, parked); acceptance requested from a maintainer. Re-audited 2027-01-01 at `651fbaa82c`: one `SessionActionsMenu` draws the sidebar ⋮, right-click and chat header menus, every row has a fixed React `key`, `collapseGroups` drops empty groups, `SessionMenuSubgroup` (from #48982) draws nothing when all its rows are absent, and `dashboard.model_picker_hidden_models` is an existing hidden-items list, written on the dashboard config route only through its `_add`/`_remove` pair. Proposes `dashboard.session_menu_hidden_rows`, a list of row ids empty by default, edited as checkboxes under Settings > Chat > Sessions and applied to all three menus; Close session, the \"Bring back to main\" rows, the \"Show PR and Issue chips on this session\" row, a linked channel's Pause, Resume and Unlink rows, the channel-setup rows and the offline row always show, an error notice is hidden with the row it explains, and an id no longer known is ignored on read. Phase 2 adds a per-submenu \"Show at top level\" switch for the fixed-row submenus #48982 added."
status: draft
author: kaiwensun
created: 2026-12-08
last-audited: 2027-01-01
audited-at: 651fbaa82c
doc-pr: null
implementation-prs: []
tracking-issues: [49144]
supersedes: []
superseded-by: []
---

# RFC: Session menu rows: let a person hide the rows they never use

**Status:** draft. Nothing built; this document changes no code. It is the design
that [#49144](https://github.com/kirodotdev/KiroCrew/issues/49144) (`tier:T3`,
parked) needs before any code: a maintainer asked on the issue for a design
sign-off first, through the request-for-change process in CONTRIBUTING.md. Every
claim was checked at `main` `651fbaa82c`. Citations name a file and a symbol, not
a line.

## Summary

A new list setting, `dashboard.session_menu_hidden_rows`, names the session menu
rows to leave out. It is empty by default, so no menu changes until someone
unchecks a row. The list is edited under **Settings > Chat > Sessions** as one
checkbox per row, in menu order, and applies to all three places the menu opens:
the sidebar row's ⋮, the row's right-click menu and the chat header menu. Close
session, the "Bring back to main" rows, the "Show PR and Issue chips on this
session" row, a linked channel's Pause, Resume and Unlink rows, the channel-setup rows and the
offline row are never listed and always show; an error notice is hidden with the
row it explains. Phase 2 adds a per-submenu "Show at top level" switch for the
menu's fixed-row submenus.

## Motivation

### Current state

- **One component draws the menu in three places.** `SessionActionsMenu`
  (`website/src/components/SessionActionsMenu.tsx`) is mounted by the sidebar row's
  ⋮ dropdown and its context menu
  (`website/src/pages/chat-sidebar/SessionRow.tsx`, the `rowActions` and
  `rowContextMenuContent` memos) and by the chat header
  (`website/src/pages/chat/ChatHeaderMenu.tsx`).
- **Every row already has a stable key.** Each item is a React element with a fixed
  `key` (`pin`, `read`, `move`, `tags`, `color`, `rename`, `auto-title`, `mute`,
  `mute-opened`, `turn-limit`, `save-favorite`, `reveal`, `open-in-tab`,
  `duplicate`, `crew-board`, `bring-back-self`, `focus-popout`, `popout`,
  `bring-back`, `reference-in-chat`, `copy`, `copy-id`, `send-instance`,
  `export-file`, `export-file-md`, `install-file`, `links`, `source-links-off`,
  `reload`, `close`). Error and
  notice rows carry their own keys (`folder-order-error`, `mute-error`,
  `mute-opened-error`, `copy-link-error`, `copy-id-error`,
  `source-links-off-error`, `offline-reason`).
- **Four submenus hold fixed rows.** #48982 grouped rows by intent. Title
  (`key="title"`) holds Rename and Regenerate title, Mute (`notifications`) holds
  Mute and "Mute sessions this one opens", Copy (`copy-group`) holds Copy link and
  Copy session ID, and Export and import (`export-group`) holds the two export
  rows and Install. Mute, Copy and Export and import are drawn by
  `SessionMenuSubgroup` (`website/src/components/SessionMenuSubgroup.tsx`), which
  renders nothing when every child is falsy. Title is written out in
  `SessionActionsMenu` itself: with both `onRename` and `onAutoTitle` it is a
  submenu, and with only one of them that one shows as a plain row. Move to
  folder, Send a copy to and Turn time limit are submenus too, but they hold a
  folder list, an instance list and a time picker.
- **Empty groups already disappear.** The rows are built as groups and passed
  through `collapseGroups`, which drops falsy entries and empty groups, so a
  separator never sits next to nothing. Many rows already self-hide this way
  (`onReveal &&`, `poppedOut &&`, `isSourceLinksOff &&`).
- **The menu is the only close in two cases.** On a phone the sidebar row draws
  only its ⋮ button (the `isMobile` branch of `rowActions`), and the `closeHint`
  prop says the menu is "the only close" there. An adopted remote-crew row has no
  hover ✕ at all (`!releaseLocally` in `rowActions`, #19958); it is removed only
  through the menu's "Remove from this machine" item.
- **"Bring back to main" has no other home.** The `omitPopout` prop leaves out the
  pop-out rows on the phone chat page but keeps "Bring back to main", because it
  "has no other home".
- **"Show PR and Issue chips on this session" is the only way back.** The menu
  no longer offers hiding a session's PR and Issue chips. A session already switched off keeps the
  `source-links-off` row, and no other dashboard control calls
  `toggleSourceLinksOff`.
- **A precedent for a hidden-items list exists.**
  `dashboard.model_picker_hidden_models` (`config/sections_dashboard.py`) hides
  models from the chat model picker. The dashboard config PUT
  (`dashboard/file_api/dashboard_config.py`) accepts only
  `model_picker_hidden_models_add` and `_remove`, and merges them into the stored
  list under the config file lock, so two windows that each change one entry do
  not overwrite each other. The full list is read-only on that route. The setting
  has a change card (`change_card_catalog_plans.py`) and a Settings row
  (`website/src/pages/settings/ChatPanel.tsx`, `useChatPanelModels.ts`).
- **Two rows are guide targets.** `sessions.row-menu.rename` and
  `sessions.row-menu.pin` are registered in
  `src/kiro_crew/docs/ui-index.generated.json` through `uiLocation(...)`, so
  `find_ui` and the guide can point at them inside the open row menu
  (`guideScope="menu:sessions.row-menu"` in `SessionRow.tsx`). The pin location
  sits on the Pin row. The rename location sits on the Title submenu's row, so a
  guide points at Title and the person finds Rename one step in.

### Problem

The top level of the menu holds about twenty entries, several of them submenus,
and the four fixed submenus hold nine more rows. Every person sees the same ones,
and which rows matter differs per person. A person who never uses, for example,
"Mute sessions this one opens", "Pop out to window" or "Turn time limit" still
reads past them, or past the submenu holding them, to reach the rows they do
use. The grouping shortened the menu but made every row inside a submenu cost one
more click, which is tedious for rows used daily, such as Rename.

## Goals

- A person can hide any menu row whose absence cannot strand a session or a
  setting.
- One setting covers all three menu surfaces.
- Nothing changes until someone unchecks a row.
- A row added, removed or given a new id later never breaks a saved list.

## Non-goals

- Reordering rows, or moving rows between groups.
- Hiding the hover buttons on a sidebar row (Fork, ✕).
- The header-only rows: those injected through `infoSlots` and `layoutSlot`
  (Keep this chat, MCP servers, `InitialPromptSubmenu`, Split down) and those
  `ChatHeaderMenu.tsx` draws above the menu (Search, and New session here on a
  phone). Open question 2.
- A per-surface list (different rows in the sidebar and the header).

## Design

### 1. The config key

`dashboard.session_menu_hidden_rows: list[str]`, default `[]`, defined in
`config/sections_dashboard.py` beside `model_picker_hidden_models` and documented
in `src/kiro_crew/docs/configuration.md`.

The key lives in the Kiro Crew's own config, so the list follows the owner across
browsers and devices. It is one list per Kiro Crew: everyone who uses the same
Kiro Crew's dashboard sees the same menu. The dashboard config PUT is guarded by
`require_owner_dashboard_request` (`dashboard_config.py`), which admits the machine
owner and, through `teammate_passes_owner_gate`
(`shared_crew/teammate_access.py`), every admitted Shared Crew teammate, because
this route is not on the teammates' owner-only list. So a teammate who hides a row
hides it for the owner and every other teammate too. That matches
`model_picker_hidden_models` and every other `dashboard.*` display setting. A list
per dashboard principal is open question 3.

### 2. Row ids

The ids are the existing React keys, collected in one exported constant,
`SESSION_MENU_ROWS`, next to the component: each entry has the id, its label key
and, where one id stands for several rendered keys, those keys. `popout` covers
`popout` and `focus-popout`, which are the same row in two states. The two export
rows stay separate ids, because a person may want one format and not the other.
The submenu keys (`title`, `notifications`, `copy-group`, `export-group`) are not
rows: a submenu goes away when all its rows are hidden.

Some keys name a component rather than a single item: `move`
(`FolderMoveSubmenu`), `color` (`SessionColorSwatches`), `turn-limit`
(`SessionTurnLimitSubmenu`), `crew-board` (`CrewBoardMenuItem`), `save-favorite`
(`SaveAsFavoriteItem`), `send-instance` (`SendToInstanceSubmenu`), `export-file`
and `export-file-md` (`ExportSessionItem`), `install-file` (`ImportSessionItem`)
and `links` (`LinkedSurfacesSection`). All but `links` draw one row or one submenu, so hiding
the key hides that row. `links` draws one row per channel the session touches, in
two kinds: an offer (`Connect to X`) for a channel the session is not bound to,
and a bound row (`Pause replies to X`, `Resume replies to X`, `Unlink from X`).
The `links` entry hides the offers only. Bound rows stay, because `Unlink from X`
is the only sever control and the session menu is its only home for a one-way
link, and so do their failure notices. The channel-setup row (for example
Discord's "add your user ID") stays too: it is drawn whatever the session is
bound to, and it also explains why a bound channel receives no messages.

The backend needs the same list to validate writes. It carries its own copy, and a
test fails when the TypeScript and Python lists differ, the pattern
`rfc-theme-labels` §3 uses for locale codes.

### 3. What can never be hidden

These ids are not in `SESSION_MENU_ROWS`, so the Settings list never offers them
and the write route refuses them:

- `close`: the only close on a phone, and the only removal for an adopted
  remote-crew row.
- `bring-back` and `bring-back-self`: the only way back from a popped-out window.
- `source-links-off`: the only way to bring back a session's PR and Issue chips.
- A linked channel's bound rows (`Pause replies to X`, `Resume replies to X`,
  `Unlink from X`) and the channel-setup rows inside `links`: see §2.
- `offline-reason`: it explains why the whole menu is disabled.

An error or notice row is not an entry of its own. It is hidden with the row it
explains: `folder-order-error` with `move`, `mute-error` with `mute`,
`mute-opened-error` with `mute-opened`, `copy-link-error` with `copy`,
`copy-id-error` with `copy-id`, and the target-list failure notice and each
offer's failure notice with the `links` offers. A notice about a row the person
hid would explain something that is not in the menu. `source-links-off-error`
always shows, as its row does.

### 4. Writes and reads

The dashboard config PUT gains `session_menu_hidden_rows_add` and
`session_menu_hidden_rows_remove`, merged into the stored list exactly as the
model picker's pair is. A write that names an id outside `SESSION_MENU_ROWS` is
refused with `400 invalid_session_menu_hidden_rows`; the full list is read-only on
that route, as `model_picker_hidden_models` is.

The list stores row ids, never labels, so a changed label or the person's language
does not affect it. On read, an id that is no longer in `SESSION_MENU_ROWS` (a row
removed, or given a new id, in a later release) is ignored, not an error. A saved
list therefore never breaks the menu, and a row whose id changed comes back
visible.

A `setting.change` card plan is added beside the model picker's in
`change_card_catalog_plans.py`, so an agent can propose the change for the person
to confirm.

### 5. The menu

`SessionActionsMenu` reads the list once and drops a hidden row, and the notices
tied to it (§3), before `collapseGroups`, so a group whose every row is hidden
disappears with its separator. A row that would self-hide anyway is unaffected.

`collapseGroups` sees React elements, not what they render. A group left holding
only elements that render nothing would therefore survive it and draw two
separators with nothing between them. It can already happen on the phone chat
header, whose "open elsewhere" group may hold only `CrewBoardMenuItem`, and hiding
makes it possible in every group, so the menu decides each such element's
visibility itself, before `collapseGroups`:

- Mute, Copy and Export and import: the menu filters the children first and leaves
  the `SessionMenuSubgroup` out when none remain. Its own `null` return keeps
  covering the flyout, but not the separators.
- `CrewBoardMenuItem` (nothing without a work ledger), `SaveAsFavoriteItem`
  (nothing in a relayed, framed or embedded pane) and `SendToInstanceSubmenu`
  (nothing without configured instances): each one's show condition moves into a
  hook that `SessionActionsMenu` reads, and the menu leaves the element out when it
  would draw nothing.
- `LinkedSurfacesSection` receives whether the offers are hidden and drops only
  them. With its offers hidden it draws nothing for a session with no bound
  channel and no channel-setup row, so the same hook pattern tells the menu when
  to leave it out.
- Title treats a hidden `rename` or `auto-title` as if its handler were absent.
  The existing branches then do the rest: hiding one of the two turns Title into
  the other row as a plain row, and hiding both draws nothing.

### 6. Settings

Under **Settings > Chat > Sessions**, a "Session menu" card lists one checkbox per
`SESSION_MENU_ROWS` entry, checked means shown, in menu order with the menu's group
breaks, and with the rows of each submenu under that submenu's name. A footnote
names the rows that always show and why. Each change sends one `_add` or
`_remove`, as the model picker row does. The row gets a `configKey` and English
search words (`settingsKeywords.ts`), as every setting must.

### 7. The guide

The rename location moves with Rename. When the person hides Regenerate title and
Title becomes a plain Rename row, that row carries `sessions.row-menu.rename`.

When a guide step points at a row the person hid (`rename` or `pin`), the open menu
shows that row for as long as the step is active, so a guide never ends at a row
that is not there. Open question 1.

## Phase 2: "Show at top level"

- `dashboard.session_menu_flat_groups: list[str]` names the fixed-row submenus
  (`title`, `notifications`, `copy-group`, `export-group`) whose visible rows sit
  directly in the menu. Same write pair, same validation, same Settings card, one
  switch per fixed-row submenu.
- A Mute, Copy or Export and import submenu left with one visible row after hiding
  shows that row at the top level on its own, as Title already does (§5).
- Move to folder, Send a copy to and Turn time limit hold a folder list, an
  instance list or a picker, so they can be hidden but not flattened.
- A flattened Title puts Rename at the top level, and the rename location moves
  to it, as in §7.

## Alternatives considered

- **Rely on grouping alone (#48973).** It shortens the menu, but rows a person uses
  daily can end up one click deeper.
- **One fixed shorter menu for everyone.** The rows one person never touches are
  another person's daily ones.
- **Store the list in the browser (`localStorage`).** It adds no config key and
  gives each browser its own menu, but each browser and device would need the
  list set again.
- **One global "flatten every submenu" switch (Phase 2).** Simpler, but it cannot
  keep a rarely used submenu such as Export and import folded while flattening
  Title.

## Open questions

1. When a guide step targets a hidden row, should the menu show the row for that
   step (§7), or should the guide say the row is hidden and link to the setting?
2. Should the header-only rows (Keep this chat, MCP servers,
   `InitialPromptSubmenu`, Split down, Search, New session here) be hideable too?
   They are passed in or drawn by `ChatHeaderMenu.tsx`, not built by
   `SessionActionsMenu`, so each would need an id at its own call site.
3. Should a Shared Crew keep one list per dashboard principal instead of one per
   Kiro Crew, so hiding a row changes only the menu of the person who hid it?
   That needs a store keyed by principal, in place of the one shared
   `dashboard.*` key.

## Rollout

1. This document, in its own pull request.
2. Phase 1 in one pull request: the key, the write pair and card plan, the menu
   filter, the Settings card in every shipped locale, and tests (the list parity
   test, write validation, merge, ignored unknown ids, the menu filter on all three
   surfaces, the never-hidden rows, a notice hidden with its row, a submenu gone
   when all its rows are hidden, no two separators in a row when every hideable
   row of a group is hidden, Title turning into a plain row, and `links` hiding
   offers while bound rows stay).
3. Phase 2 in its own pull request after Phase 1.
