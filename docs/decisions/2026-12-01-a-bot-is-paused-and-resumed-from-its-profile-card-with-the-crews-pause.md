# A Bot is paused and resumed from its Profile card, with the same pause a conductor mode crew has

Summary: A Bot's Profile card has Pause and Resume, the same pause a conductor mode crew has with the Bot's thread as its root: its turn and running workers stop, its Heartbeat, check-ins and own schedules skip and messages wait until Resume, which continues what Pause stopped; it survives a restart, and a run already going, a several-agent schedule and chats that run the Bot elsewhere are not held.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

A Bot gets the same Pause and Resume a conductor mode crew already has, with the
Bot's own thread as the crew's root, from a Pause button on its Profile card: Pause
stops its current turn and every running worker now (a turn waiting on the person
is left as it is), and until Resume nothing starts on its own (messages and worker
reports wait, its Heartbeat and check-ins skip, every schedule that runs as this
Bot alone skips, a one-time one being set aside); the pause survives a reload and a
restart (a restart drops the worker reports that were waiting), deletes nothing,
and shows as Paused on the Bots page and on its Schedules tab; Resume continues
exactly what Pause stopped and sends what waited, and skipped runs are not made up.
A scheduled run already going, a schedule that runs several agents in turn, and
chats that run the Bot elsewhere are not held, and the confirm says so.

## Why

- It reuses the one pause the product already has, so a Bot and a crew never mean
  different things by "paused", and nothing changes for a Bot until someone presses
  Pause.
- Multi-select bulk pause, a Pause button on each Bots page row, and pausing from a
  channel or the command line stay open on the issue; the automatic pause stays with
  #36916, and would use this same pause.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43483#issuecomment-7298861716 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43483 -- the issue.
