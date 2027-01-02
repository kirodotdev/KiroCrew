# Always allow on an irreversible cloud command card has three tiers: this exact command, this command with any arguments, or the whole rule

Summary: On the owner's own chat, a soft-confirm card's Always allow is one trigger with three tiers: this exact command, this command with any arguments (`aws s3 rb`), or the whole rule (the row off, as before); the narrower two compare parsed words with global value options ignored, are owner-only and audited, and are listed in Settings > Security > Irreversible cloud commands for removal (supersedes the 2026-12-12 soft-confirm entry's "Always allow turns the row off" part).
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-12
Supersedes: 2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md (only its "Always allow turns that one row off" part; everything else in it stands)

## Decision
On the owner's own dashboard chat, the soft-confirm card's Always allow is one trigger with three tiers, narrowest first: this exact command (the parsed command as run), this command with any arguments (shown as its root, for example `aws s3 rb`), or every command of this rule (the row is turned off, as before); both narrower tiers compare the parsed words, never the raw text, a global option that takes a value (`--region`, `--profile`) does not change a match, they are written only by the owner through the existing owner-only keystone writer with an audit entry, and Settings > Security > Irreversible cloud commands lists each one as a row the owner can remove.

## Why
Turning off the whole row (every irreversible `aws s3` verb at once) is wider than most people mean when they press Always allow on one command. The owner asked for tiers like the Trust menu on a normal approval card. Normal and Trust only, as before; YOLO and runs with nobody to ask are unchanged.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7668601878 (this ruling)
- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7659821608 (the soft-confirm ruling this narrows)
