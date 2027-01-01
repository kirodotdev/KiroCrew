# Settings is grouped by what each page is for

Summary: Settings opens with Kiro account, General (language first, then the app controls, desktop window and Import / Export) and Usage (usage and WakaTime, at `/settings/usage?view=wakatime`); Overview is gone (status to About, phone card to Remote Crew); Display opens on Appearance, Show Discover sits in Display > Sidebar and Overlays in Display > Appearance; how each switch behaves is unchanged (supersedes the placements of the 2026-11-24 and 2026-11-07 entries and the panel address of the 2026-11-14 entry).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-05
Supersedes: 2026-11-24-the-discover-sidebar-row-can-be-turned-off-in-each-browser.md (where the switch is drawn only), 2026-11-07-a-registered-themes-overlays-can-be-turned-off.md (where the switch is drawn only), 2026-11-14-desktop-wakatime-connect-opens-the-browser.md (the panel's address only)

## Decision

Settings opens with Kiro account, then General, then Usage. General holds the
language first, then the touch layout, the top bar search, Reopen where I left
off, Reverse trackpad swipe, the Command Bar, Explore, the desktop window
choices, and Import / Export. Usage holds the sessions and messages summary and
WakaTime, so the WakaTime panel's address is `/settings/usage?view=wakatime`.
Overview is gone: its health and counts open About, its phone card opens Remote
Crew, and its old addresses forward to those pages. Memory sits under
Preferences.

Display opens on Appearance: the live preview beside the mode and Translucent
panels, the theme chips under them, then zoom and font, then custom and
installed themes, with each theme's Experience parts (Overlays included).
Display > Sidebar holds which pages the sidebar lists: Show Task Runner, Show
Discover in the sidebar and Show Channels. Chat or CLI is the first row of Chat >
Transcript. Session colors and the session card rows sit at the foot of Chat >
Sessions.

Everything the three superseded entries decided about how each switch or the
desktop WakaTime flow behaves stays as it was; only where the switch is drawn,
and the panel's address, change.

## Why

- Each page holds one kind of thing: how the whole app looks (Display), how
  chats and the sessions list behave (Chat), choices about the app itself
  (General). Session colors only change the sessions list, so they live with it.
- The language is the setting a new user looks for first, so it is the first
  row of General, where macOS and iOS keep it.
- Overview showed status, not settings, and each of its parts has a better home.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/47701#issuecomment-7449176580 --
  the maintainer's restatement on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/47566#issuecomment-7431130990 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/47564 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/47566 -- the pull request that
  regroups Settings.
