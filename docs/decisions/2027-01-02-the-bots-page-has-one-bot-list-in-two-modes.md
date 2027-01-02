# The Bots page has one Bot list in two modes

Summary: The Bots page's Bot list floats out of the header chip on hover as a compact list (search, all Bots, New bot, Import from file) or stays pinned at full height as the full list (teams, filters, the count), one sidebar button at the top left switches between them, and the Pause or resume bots menu moves from the count line to a dots menu in the pinned list's header (supersedes the 2026-12-03 entry, in part).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2027-01-02
Supersedes: 2026-12-03-several-bots-are-paused-or-resumed-at-once-from-the-bots-page-list.md (in part: only that the **Pause or resume bots** menu sits on the count line with an icon and text)

## Decision

The Bots page has one Bot list in two modes, and one sidebar button at its top left switches between them.

- **Floating.** It shows when the person hovers the chip, over the chat, and it is compact: search, all Bots, **New bot** and **Import from file**.
- **Pinned.** It stays open at full height and is the full list, with teams, filters, the count and **Pause or resume bots**.
- **Pause or resume bots** is a dots menu in the header of the pinned list.

Everything else in the 2026-12-03 entry stands: who sees the menu and when, **Pause bots…** and **Resume bots…**, the dialog and what it says at the end, and what is declined.

## Why

- The maintainer's statement, 2027-01-02: "My decision for the Bots page: the Bot list has two modes. Floating: it shows when you hover the chip, over the chat, and it is compact: search, all Bots, New bot and Import from file. Pinned: it stays open at full height, and it is the full list, with teams, filters, the count and Pause or resume. One sidebar button at the top left switches between them. This replaces the hover list from #56391."
- In the same statement: "'Pause or resume bots' moves from the count line to a dots menu in the header of the pinned list. This changes only that point of docs/decisions/2026-12-03-several-bots-are-paused-or-resumed-at-once-from-the-bots-page-list.md; the rest of that entry stands."

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63918#pullrequestreview-6587416745 -- the maintainer's statement, on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/63803#issuecomment-8296426486 -- the same statement on the issue. An agent posted this record from the maintainer's account and says so in it.
- https://github.com/kirodotdev/KiroCrew/issues/63803#issuecomment-8295908211 -- the maintainer's first statement, on the two modes alone.
- https://github.com/kirodotdev/KiroCrew/pull/56391 -- the hover list it replaces.
