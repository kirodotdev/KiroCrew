# The legacy memory migration skips a file that is not UTF-8 and names it

Summary: The legacy memory migration skips a `preferences.md` or `projects.md` that is not UTF-8 text (a UTF-16 save) with a warning naming it and saying to re-save it as UTF-8 and run `kirocrew memory migrate`, counts it as one skipped item and migrates every other source; the boot's legacy-memory check counts such a file, and the boot still marks memory as migrated; the file is not decoded as UTF-16.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

When a legacy `preferences.md` or `projects.md` is not UTF-8 text (for example UTF-16, which Windows PowerShell 5.1 writes by default), the migration to the vector store skips that file whole with a warning that names it and says to re-save it as UTF-8 and run `kirocrew memory migrate`, counts it as one skipped item and still migrates every other source; the boot's legacy-memory check counts such a file, and the boot then marks memory as migrated as after any other skip; the file is not decoded as UTF-16.

## Why

- The migration already skips an unreadable history day or lessons line this way and still finishes.
- Decoding UTF-16 here would need a new kind of read on the memory file interface for one one-way import; the strict decode the read-modify-write callers use stays as it is.
- Without the check counting such a file, a boot whose only legacy file is UTF-16 would mark memory as migrated with nothing said.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42280#issuecomment-7252641818 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/42280 -- the issue (acceptance item 2).
