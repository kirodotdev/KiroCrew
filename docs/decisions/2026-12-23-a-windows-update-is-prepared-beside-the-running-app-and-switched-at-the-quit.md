# A Windows update is prepared beside the running app and switched in at the quit

Summary: The Windows desktop app has an update unpacked beside the installed files while it runs, offers the restart then, and the quit only swaps the two versions by renaming, with no installer window; the old version's files are not checked or moved one by one and there is no way back once the new one is in; a swap that cannot go through leaves the old version, and with too little free disk space the update is declined (supersedes the 2026-12-08 overnight entry's accepted installer window in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23
Supersedes: 2026-12-08-updates-install-overnight-and-never-pop-up.md (in part)

## Decision

The Windows desktop app has a downloaded update unpacked into a folder beside the
installed files while the app runs, the quit or restart only swaps the two versions
by renaming, and the new version deletes the old one after its start.

- The restart is offered once the update is unpacked, and such an update shows no
  installer window.
- The installer no longer checks the old version's files one by one, does not move
  them one by one and does not run the old version's uninstaller. There is no way
  back to the old version once the new one is in.
- If the new version cannot go in, the old one stays, and an installer that shows its
  window says why.
- An app that a person opens while an update still unpacks is not ended. The update goes
  in at the next quit.
- With too little free disk space the update is declined, with a text that says how much
  must be free. The old version stays.

Superseded in part: in the 2026-12-08 entry, "On Windows the installer asks nothing but
shows its own progress window during the night's install; that window is accepted" now
holds only for an update that was not prepared. Every other rule of that entry stands:
an update is applied only by the person's own quit or restart or by the night's one
restart.

## Why

The maintainer's words of 2026-12-23, translated: "Installing an update and restarting
the Windows app is very slow, sometimes 5 minutes. Fix it." And on how: "We follow
Chrome. Checking old files one by one is not needed. Moving them one by one instead of
deleting: not needed either, why would we want to undo?"

Measured on a 4-processor machine with Defender on, from Restart now to the first
session row: 121 seconds before, about 10 seconds with a prepared update and 51 to 53
seconds without. With all processors busy it was 292 seconds before.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60125#issuecomment-8100622135 -- the
  maintainer's restatement on the pull request that adds this entry.
