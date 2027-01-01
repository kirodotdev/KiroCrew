# The shutdown route goes on during a worktree removal or a cutover

Summary: `POST /api/shutdown` stops the gateway for every caller during a worktree removal or a cutover's writes: a person's Quit in the desktop app goes on unchanged, and so do the quit for an update, a relaunch or the operating system ending the session, the desktop Restart and the switch to a remote crew; a caller that must not cut that work asks `held_off` first, as `kirocrew stop` and `kirocrew restart` do.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-06

## Decision

`POST /api/shutdown` stops the gateway for every caller while a worktree removal or a
cutover's writes are in progress: a person's Quit in the desktop app goes on, unchanged,
and so do the same quit when it is for an update, a relaunch or the operating system
ending the session, the desktop app's Restart and its switch to a remote crew. A caller
that must not cut that work asks the gateway first (`held_off`), as `kirocrew stop`,
`kirocrew restart` and the desktop app's restart from its fallback page do.

## Why

Every desktop caller of the route stops the gateway with a signal when the route does
not accept, and on Windows that signal is a forced tree kill that skips saving
sessions, memory and schedules, so a refusal at the route would not save the removal or
the cutover and would lose that flush. Honouring a refusal would mean a Quit, Restart or
update that waits or asks the person to do something new.

## Evidence

- The maintainer decision on issue 46555:
  https://github.com/kirodotdev/KiroCrew/issues/46555#issuecomment-7457725210
