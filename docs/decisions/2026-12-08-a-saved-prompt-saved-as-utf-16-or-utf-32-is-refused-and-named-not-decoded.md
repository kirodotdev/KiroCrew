# A saved prompt saved as UTF-16 or UTF-32 is refused and named, not decoded

Summary: A saved prompt saved as UTF-16 (with or without a byte-order mark) or as UTF-32 with a mark is not decoded: an `@<name>` mention or `/prompts get <name>` of it is refused with the shared "re-save it as UTF-8" reason and sends nothing from the file, and its Prompts tab row shows that reason where the description goes; UTF-8, with or without a mark, reads as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-08

## Decision

A saved prompt stays UTF-8 (a UTF-8 byte-order mark is accepted): one saved as UTF-16,
with or without a mark, or as UTF-32 with a mark is not decoded. An `@<name>` mention or
`/prompts get <name>` of it is refused with the shared "it is saved as UTF-16; re-save it
as UTF-8" reason and sends nothing from the file to the agent, and its Prompts tab row
shows that same reason where the description goes.

## Why

- Skills, steering files and the legacy memory files, the other instruction files a person
  writes, already skip such a file and name it with that same re-save line.
- Decoding only on a UTF-16 mark would read a UTF-32 file, whose mark begins with the
  UTF-16 one, as garbage, and would leave UTF-16 saved without a mark as it is.
- The prompt editor writes the file back, so it keeps its strict decode.

## Evidence

- The maintainer decision on issue 49528:
  https://github.com/kirodotdev/KiroCrew/issues/49528#issuecomment-7534394224
- https://github.com/kirodotdev/KiroCrew/issues/49528 -- the issue.
