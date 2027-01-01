# Wiping the root or the home directory itself is always refused

Summary: Supersedes, in part, the 2026-12-09 ship-off entry, the 2026-12-08 override-card entry and the 2026-12-12 YOLO held-rules entry. Recursive force deletion of the filesystem root or the home directory itself (`rm -rf /`, `rm -rf ~`, any spelling the rm floor reads, `sudo`/`env`/`timeout` included) is refused in every edition with no toggle and no session override; the `local-destructive-rm-rf-root`/`-home` rows keep their switches for paths under them.
Decided by: @bolichen97 (maintainer)
Date: 2026-12-11
Supersedes: 2026-12-09-built-in-denied-command-rules-ship-off-and-owners-turn-them-on.md (in part: with no opt-in, recursive force deletion of the root or home directory itself is now refused)
Supersedes: 2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md (in part: a `rm -rf /` or `rm -rf ~` of the root or home directory itself offers no override card at all, instead of a card held for a person)
Supersedes: 2026-12-12-yolo-also-answers-the-held-override-rules.md (in part: a wipe of the root or home directory itself has no card for a live YOLO to answer; a delete under them keeps the row's card)

## Decision
Recursive force deletion of the filesystem root or the home directory itself (`rm -rf /`, `rm -rf ~`, in any spelling the rm floor reads, behind launchers such as `sudo`, `env` and `timeout` too) is refused in every edition with no toggle and no session override. The `local-destructive-rm-rf-root` and `local-destructive-rm-rf-home` rows keep their switches and, like every built-in rule, ship off: turned on they also refuse paths under the root or home (`rm -rf /opt/build`, `rm -rf ~/proj`), turned off those paths run.

## Why
Built-in rules ship off by the 2026-12-09 ruling, which left a prompt-injected agent free to wipe the whole machine or the owner's home directory. Locking only the root and home directory themselves closes that loss without refusing ordinary deletes of project or build folders, which is why the two broad rows stay switchable.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7658741550 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7576674293 -- the ruling that ships built-in rules off.
