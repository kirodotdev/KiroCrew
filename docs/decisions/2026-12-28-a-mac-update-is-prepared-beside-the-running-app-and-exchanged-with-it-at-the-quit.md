# A Mac update is prepared beside the running app and exchanged with it at the quit

Summary: The Mac app unpacks and checks a downloaded update beside itself while it runs and exchanges the two versions at the quit; Squirrel stays as the fallback. After a quit that put an update in the app opens again, behind the other windows when it was a plain quit. The signature is checked a second time at the quit, within a limit.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

The Mac app unpacks and checks a downloaded update beside itself while it runs, and at
the quit or restart it exchanges the two versions itself. Squirrel, which installed
every Mac update before, stays as the fallback, as the ordinary installer does on
Windows.

- The restart is offered once the update is unpacked, checked and looked through by
  macOS.
- After every quit that puts in an update the app opens again by itself. After a restart
  it comes in front. After a plain quit its window is there behind what the person does by
  then, and it does not take the keyboard. An update that Squirrel installs opens the app
  in front, as before.
- When such an update could not go in, the version that is there comes back in the same
  way, once: if the next quit cannot put it in either, the app stays closed.
- The app does not open again when macOS ends the session (log-out, restart, shut-down).
  Such a quit installs nothing and is not held up; the update waits for the next quit. A
  quit that has no update to put in leaves the app closed, as before.
- None of this reaches an app that another program installs and updates.
- The signature of the waiting update is checked a second time at the quit, although a
  person waits for it. The check has a limit. An update that does not pass it, or not
  in time, goes in through Squirrel.
- Squirrel installs what cannot be prepared: an app this person may not change, an app
  on another disk, too little free disk space, a quit during the preparation, and a
  version whose exchange macOS refused.
- The preparation runs beside the person's work, with macOS letting that work go first,
  but not at the lowest priority: a person who has clicked Download waits for it.

No earlier entry changes. An update is still applied only by the person's own quit or
restart or by the night's one restart, and nothing is installed before that quit.

## Why

The maintainer asked for a Mac update that goes in fast, by moving the slow steps to the
time while the app still runs, and for an app that opens again by itself after a quit
that put an update in. The details above were settled by the maintainer's assistant, to
whom the maintainer left them; the comment below lists both.

Measured on an M2 Mac with macOS 26.2, from "Restart now" to the first session row: 58.6
seconds before. With a prepared update 3.9 seconds right after the preparation, and when
its files are no longer in the Mac's memory 7.2 seconds from the internal disk and 19.1
seconds from a network disk. The second signature check is 2 seconds of the first number
and 4 to 5, or 17 to 18, seconds of the others.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/61738#issuecomment-8169880245 -- the
  restatement on the pull request that adds this entry.
