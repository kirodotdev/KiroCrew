# Windows read commands count as reads in the read-only shell check

Summary: On Windows only, the read-only shell check recognises `dir`, `type`, `findstr`, `Get-Content`, `Get-ChildItem` and `Select-String` as reads, so a plain Windows read runs without an approval card under "Trust read-only commands"; `where` and `more` stay unlisted and redirects and non-read pipes still ask.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

On Windows only, the read-only shell check recognises `dir`, `type`, `findstr`,
`Get-Content`, `Get-ChildItem` and `Select-String` (any case) as reads, so under
"Trust read-only commands" a plain Windows read runs without an approval card the
way `cat` and `ls` already do; `where` and `more` stay unlisted, and redirects,
pipes into a command that is not a read filter and every other rule of the check
still apply.

## Why

- A Windows user with "Trust read-only commands" on saw an approval card for every
  `dir`, `type` and `findstr` an agent ran, and none for the POSIX spellings.
- The PowerShell names are already in the Windows command-name check's measured
  set of harmless names; `where` and `more` are kept out of that set (one takes a
  script block, the other opens a pager), so the two checks agree.
- Nothing changes on macOS or Linux.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50158#issuecomment-7564647415 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/50158 -- the report.
