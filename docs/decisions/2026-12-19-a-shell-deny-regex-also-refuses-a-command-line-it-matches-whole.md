# A shell deny regex also refuses a command line it matches whole, as kiro-cli read it

Summary: The gate also reads each `shell.deniedCommands` entry it judges against the whole command line, anchored at both ends as kiro-cli did, and refuses a command it matches whole, one inside `( )`, `$( )` or backticks included; a reading it cannot finish never clears a command (supersedes, in part, the 2026-12-15 per-command entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-19
Supersedes: 2026-12-15-a-shell-deny-with-an-alternation-inside-a-group-a-dollar-assertion-or-a-named-group-is-judged-per-command.md (in part: "such an entry refuses a command only when it matches one of the command's pieces"; every other part stands, including what a Bot's worker holds for a person's answer)

## Decision

Kiro Crew's gate reads every `shell.deniedCommands` entry it judges against the whole command line as well, anchored at both ends as kiro-cli compiles it, and refuses a command that entry matches whole, a command inside `( )`, `$( )` or backticks included; it still refuses a command whose pieces the entry matches, and a reading it cannot finish never clears a command.

## Why

- The maintainer chose this reading on 2026-12-19: match the whole line with `\A..\z`, as kiro-cli did, so a command inside `( )`, `$( )` or backticks is refused too.
- kiro-cli compiles each entry anchored at both ends and matches it against the whole command line (the premise `src/kiro_crew/platform/allowed_commands.py` records). On KAS, an entry the engine cannot carry as a glob reached only Kiro Crew's per-piece reading, so a command the gate could not split got the ordinary approval prompt where kiro-cli refused it.
- A whole-line match only adds refusals: nothing refused before is allowed now.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56042#issuecomment-7881498746 --
  the maintainer restates this decision.
- https://github.com/kirodotdev/KiroCrew/issues/56028 -- the issue, item 2.
