# A session card can show only its title, with one mark after it for what needs the person

Summary: Settings > Chat > Sessions has "Title-Only Session Cards", off by default and kept per browser; on, a session card shows only its title, hiding the agent, status and linked-items lines, with one labelled mark after the title for what needs the person or live work, plus the mute mark, the runs-elsewhere badge, a code channel's marks and a Conductor mode root's bolt.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

Settings > Chat > Sessions has "Title-Only Session Cards", off by default and kept
per browser; on, a sidebar session card shows only its title line, hiding the agent
line whatever "Show Agent Name on Session Cards" says, the status line, the
linked-items count and the chips, and after the title it keeps one labelled mark,
in the full card's words, for a state that needs the person or for live work, plus
the mute mark, the runs-elsewhere badge, a code channel's marks and a Conductor
mode root's bolt; the member name does not move into the tooltip, and History
cards are unchanged. The one second line is a Conductor mode root's failed crew
read: while it lasts, the card keeps the full card's crew line under the title,
so the error notice and its hand-off show at rest instead of behind a glyph.

## Why

- The request is to see more sessions at once, with idle cards cut to the title
  while an active session still shows what it is doing; one switch whose
  title-line mark stands in for "Status only" does that with one new setting
  instead of two.
- The marks follow the title so every title starts at the same x, as a full
  Conductor mode row's does; the runs-elsewhere badge stays because it changes
  where the session runs.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/29337#issuecomment-6673977446 -- the
  maintainer's ruling on the shape.
- https://github.com/kirodotdev/KiroCrew/issues/29337#issuecomment-7236207727 --
  title-only cards hide the agent line whatever the agent-name switch says.
- https://github.com/kirodotdev/KiroCrew/issues/29337#issuecomment-7248582802 -- the
  maintainer's ruling on the marks' place and the pull request that delivers it.
- https://github.com/kirodotdev/KiroCrew/pull/23512 -- the reviewed change it builds on.
