# In a chat that has messages, the input box switch that turns conductor mode on is a bolt alone

Summary: In a chat that already has messages, the input box switch that turns conductor mode on shows the bolt alone at every width, drawn like the approval mode button beside it, with its accessible name, pressed state and tooltip kept; the chip above a new chat's input box keeps its text label (supersedes, in part, the 2026-11-17 entry for that one switch).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-05
Supersedes: 2026-11-17-active-conductor-mode-uses-one-bolt.md (in part: "The labelled control that turns conductor mode on keeps its name", for the switch beside the approval mode button in the input box of a chat that already has messages)

## Decision

In the chat input box, the switch that turns conductor mode on in a chat that
already has messages shows the lightning bolt alone at every width, drawn like
the approval mode button beside it. It keeps its accessible name "Conductor
mode", its pressed state and its tooltip. The "Conductor mode" chip above a new
chat's input box keeps its text label.

## Why

- The words wrap onto two lines on a phone and make the icon row taller.
- Every other control in that row is an icon.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/47914#issuecomment-7447592871 -- the
  maintainer's decision, stated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/47907 -- the issue, with the
  measured wrap on a phone.
