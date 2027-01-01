# After a quit that puts in a Windows update the app opens again, behind the other windows

Summary: After every quit that puts in an update the Windows app opens again: in front after a restart, behind the other windows and without the keyboard after a plain quit. Not when Windows ends the session, and only once in a row when the update could not go in.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

After every quit that puts in an update the Windows app opens again by itself.

- After a restart it comes in front, as before. After a plain quit its window is there
  behind what the person does by then, and it does not take the keyboard. A person who
  opens the app while the update goes in gets it in front.
- When the update could not go in, the version that is there comes back in the same way,
  once: if the next quit cannot put it in either, the app stays closed and a box says why.
  Not covered yet: an update for all users that nobody consents to at the administrator
  prompt. The app stays closed then, as before.
- The app does not open again when Windows ends the session (shut-down, restart, sign-out).
  No installer is started then, nothing holds the end of the session up, and nothing opens
  by itself at the next sign-in because of it.
- A quit that has no update to put in leaves the app closed, as before. So does a run of
  Setup by hand without its last page, and an uninstall.
- None of this reaches an app that another program installs and updates.

No earlier entry changes. An update is still applied only by the person's own quit or
restart or by the night's one restart.

## Why

The maintainer asked for an app that opens again by itself after a quit that put an update
in, on the Mac and on Windows. The details above were settled by the maintainer's
assistant, to whom the maintainer left them; the comment below lists both.

Until now the app stayed closed after such a quit, and scheduled jobs and chat channels
stopped with it until somebody noticed. #57638 had pinned that. A Mac app has always come
back.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/61932#issuecomment-8174342005 -- the
  restatement on the pull request that adds this entry.
