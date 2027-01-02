# A skill name too long for the filesystem is a 404 where Python reports it absent

Summary: `/api/skills/{name}` with a name too long for the filesystem answers the coded 400 `name_too_long` where Python's existence check raises for it (as on 3.12 and 3.13 on Linux and macOS) and 404 where the check reports it absent (as from 3.14); there is no length check of Kiro Crew's own.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

`GET`, `PUT` and `DELETE /api/skills/{name}` with a name too long for the filesystem
answer the coded 400 `name_too_long` where Python's existence check raises for that
name (as on Python 3.12 and 3.13 on Linux and macOS), and 404 where the check reports it
absent (as from Python 3.14); Kiro Crew adds no length check of its own.

## Why

- From Python 3.14, `Path.exists()` and `Path.is_dir()` report a name the filesystem
  refuses for its length as absent instead of raising, so the route finds no skill.
- A 404 is true, since no skill can exist under that name, and it is not the uncoded
  500 the 400 was added against.
- Nothing changes on Python 3.12.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/40270#issuecomment-7316123658 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/40270 -- the issue.
