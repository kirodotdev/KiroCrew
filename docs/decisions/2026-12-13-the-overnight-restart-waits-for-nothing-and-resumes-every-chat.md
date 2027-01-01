# The overnight restart waits for nothing and resumes every chat

Summary: At its time, with an update waiting, the overnight update restarts the gateway and the desktop app hosting it at once: no grace, no wait for work it cannot resume, a version that failed before is tried again; only the switch and the operator's kill switch stop it, at most once a night, and the chats it cut resume in order, with the ones an update cut by deleting the running version.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13
Supersedes: 2026-12-08-updates-install-overnight-and-never-pop-up.md (in part)

## Decision

At its time each night, when an update is waiting, the overnight update
restarts the whole Kiro Crew at once: the gateway, and the desktop app with it
when the app hosts the gateway. It waits for nothing and skips nothing it can
do. It gives running work no grace, does not wait for work the restart cannot
resume, and tries a version that did not come in on an earlier night again.
Only the person's **Update overnight** switch and the operator's switch for
automatic restarts stop it, and it still restarts at most once a night. Every
chat comes back as before, with YOLO and chat trust kept, and the chats it cut
resume in order. A chat whose turn failed earlier because an update deleted the
version the gateway runs from (the "was removed, so it cannot start an agent"
card) resumes with them, since this restart is the first chance it has to run.
The restart lands on the new version and never falls back to the old one; a
version that does not come in is tried again the next night, and the bell entry
and the About page say why, with no pop-up.

Superseded in part, in the 2026-12-08 entry: "It restarts even when work is
running, after a grace of at most a minute" (no grace now); "A restart that
did not bring the version in is not tried again for that version" (it is tried
again the next night; the one bell entry stays); and the bullet "The restart
waits only for work nothing would resume ... It waits up to the window's end
and otherwise tries the next night" (it waits for none of it; such work is cut
and counted in the log). Every other rule of that entry stands.

## Why

The maintainer, 2026-12-13, in his words:

> 我们半夜重启要的就是重启整个 Gateway 加 electron app 而不是等

What we want at midnight is to restart the whole gateway and the Electron app,
not to wait.

The same day he set the bar for an install manager deleting the old version
under a running gateway: that is fine, as long as Trust and YOLO are kept and
every session restarts by itself. A chat cut when the version it ran from was
deleted is one of those sessions.

The maintainer restated the ruling on the pull request that adds this entry,
with the version rule of the same day: the restart lands on the new version and
never falls back to the old one, and a version that did not come in is tried
again the next night with the reason shown, no pop-up.

## Evidence

- Maintainer ruling, restated on #52123:
  https://github.com/kirodotdev/KiroCrew/pull/52123#issuecomment-7680209383
- Issue: https://github.com/kirodotdev/KiroCrew/issues/52121
