# A Windows update is prepared beside the running app and switched in at the quit

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23
Supersedes: 2026-12-08-updates-install-overnight-and-never-pop-up.md (in part)

## Decision

The Windows desktop app has a downloaded update unpacked into a folder beside the
installed files while the app runs, the quit or restart only swaps the two versions
by renaming, and the new version deletes the old one after its start.

- The restart is offered once the update is unpacked. The installer then shows no
  window.
- The installer no longer checks the old version's files one by one, does not move
  them one by one and does not run the old version's uninstaller. There is no way
  back to the old version once the new one is in.
- If the new version cannot go in, the old one is put back at once and stays. An
  installer that shows its window says why, in a box that closes by itself after half
  a minute.
- An app that a person opens while an update still unpacks after the quit is not ended.
  It is the old version, the installer leaves it alone, and the update goes in at the
  next quit.
- With less free disk space than an update needs, the update is declined while the app
  still runs, with a text that says how much to free. The old version stays. The first
  update from a version before this one can only be declined after the quit: the
  installer's box then says how much is needed and how much is free.
- An install for all users, and an update that could not be prepared, unpack at the
  quit, in the installer's progress window, with the old version in place until the
  swap.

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

- The maintainer restates this decision in a comment on the pull request that adds this
  entry (rule 4 of this directory). The link is added here when that comment exists.
