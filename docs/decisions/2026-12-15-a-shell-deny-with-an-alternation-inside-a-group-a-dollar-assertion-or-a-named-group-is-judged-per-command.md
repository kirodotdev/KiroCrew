# A shell deny with an alternation inside a group, a `$` assertion or a named group is judged per command

Summary: A `shell.deniedCommands` regex with an alternation inside a group, a `$` assertion before its end or a named group is judged per command when it writes no redirect, separator or substitution character: it refuses a command only when it matches one of the command's pieces, and on a Bot's worker holds a command that is not read-only for a person's answer when it may match it whole or by a leading piece or the gate cannot read it, while a top-level alternation and an entry writing such a character still hold every such command (supersedes, in part, the 2026-11-13 entry for which deny shapes count as judged).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15
Supersedes: 2026-11-13-a-bots-worker-carries-the-agents-tool-grants.md (in part: which `shell.deniedCommands` entries count as ones that "cannot be enforced exactly", and its option not chosen "teach Kiro Crew's command reader regex alternation so those denies are refused outright", which this entry takes; every other part of that entry stands, including that while an entry Kiro Crew cannot judge is carried, a shell command that is not read-only never runs on that worker without a person's answer)

## Decision

Kiro Crew's gate judges a `shell.deniedCommands` regex per command, as it judges any other entry it reads, when the regex has an alternation inside a group, a `$` assertion before its end or a named group and writes no redirect, separator or substitution character in any branch or class: such an entry refuses a command only when it matches one of the command's pieces, and on a Bot's worker it holds a shell command that is not read-only for a person's answer when it may match that command whole or by a leading piece, or the gate cannot read the command; on that worker a top-level alternation, an entry that writes such a character and syntax Kiro Crew does not read still hold every shell command that is not read-only.

## Why

- The maintainer accepted judging `deniedCommands` regexes by grouped alternation: "It makes the judgment more exact, nothing denied before becomes allowed, and it has tests and a real-machine run."
- The 2026-11-13 entry holds a Bot worker's shell while a deny entry nobody can judge is carried, and lists teaching Kiro Crew's command reader regex alternation as "right later, but a larger change than this one". This is that change.
- kiro-cli compiles each entry anchored at both ends (the premise `src/kiro_crew/platform/allowed_commands.py` records), so an alternation inside a group reads the same in its engine and in Kiro Crew's reader. Only a top-level alternation depends on that anchoring, and it stays unread.
- Before this change, an entry whose text has a shell character as regex syntax held every shell command that is not read-only on a Bot's worker. The gate judges each command of a chain on its own, so such an entry keeps that hold for a command it may match as a whole or by a leading piece.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/46356#issuecomment-7726413561 -- the maintainer's sign-off on the change, which asks for this entry with this decider and date.
- https://github.com/kirodotdev/KiroCrew/pull/46356 -- the change that applies it.
- https://github.com/kirodotdev/KiroCrew/issues/46354 -- the report: a deny regex with an alternation inside a group was dropped and named as having no effect.
- https://github.com/kirodotdev/KiroCrew/pull/46356#issuecomment-7649057496 -- the review that asks for this entry and names the `$` assertion and named-group cases.
