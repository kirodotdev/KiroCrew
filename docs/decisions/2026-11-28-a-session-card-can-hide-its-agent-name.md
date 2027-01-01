# A session card can hide its agent name, and the rest of that line moves beside the title where it fits

Summary: Settings > Chat > Sessions has "Show Agent Name on Session Cards", on by default and kept per browser; off drops the agent name, and where the rest of that line fits beside the title it moves there with the time, so the card loses a row; Conductor mode, crewmate, remote, Members-page, conductor and code-channel rows and rows with linked items keep that line.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

Settings > Chat > Sessions has "Show Agent Name on Session Cards", on by default and kept
per browser with Title Lines and Preview Lines; off drops the agent name from a session
card, and when the rest of that line fits beside the title, with the title keeping at
least half the row, it moves up there with the time so the card loses a row; otherwise
that line stays, and it always stays on Conductor mode, crewmate, remote, Members-page,
conductor and code-channel rows and on rows with linked items. A title-only card
setting, where one is on, hides that line whatever this switch says; this entry decides
nothing else about title-only cards.

## Why

- The request is to stop repeating the same agent name on every card and keep the time;
  one switch for the name is the smallest change that does both, and title-only cards
  cannot, because they also hide the time.
- It is a second setting beside title-only cards, which the 2026-11-06 ruling on the
  settings-to-hide-rows request had preferred to avoid; that ruling was changed for the
  agent row only, in public, on the same request.
- The default card is unchanged, so the three-line row layout every card has today stays
  as it is unless a person turns the name off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/21239#issuecomment-7236207488 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/29337#issuecomment-7236207727 -- the change to the 2026-11-06 ruling.
- https://github.com/kirodotdev/KiroCrew/issues/21239 -- the request.
