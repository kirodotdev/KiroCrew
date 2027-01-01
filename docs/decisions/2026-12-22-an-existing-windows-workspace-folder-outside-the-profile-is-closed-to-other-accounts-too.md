# An existing Windows workspace folder outside the profile is closed to other accounts too

Summary: On Windows, a workspace folder outside the user's profile that already exists is closed to the other accounts on the computer too, as a workspace folder Kiro Crew creates there is; the refusals and the one-time pass proposed in the issue's 2026-12-14 comment (for a session folder that carries a grant of its own for another account) are not part of it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22

## Decision

On Windows, a workspace folder outside the user's profile that already exists is closed
to the other accounts on the computer too, as a workspace folder Kiro Crew creates there
is; the refusals and the one-time pass proposed in the issue's 2026-12-14 comment (for a
session folder that carries a grant of its own for another account) are not part of it.

## Why

- A folder Kiro Crew creates was closed first; one that already exists kept what its
  parent folder gives, which on a second drive lets every other local account change it.
- The refusals and the one-time pass would stop folders that work today or undo access a
  person set on purpose.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52049#issuecomment-7937431259 -- the
  maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/pull/57024#issuecomment-7973662820 -- the
  maintainer's choice for this pull request, restated.
- https://github.com/kirodotdev/KiroCrew/issues/52049 -- the issue.
