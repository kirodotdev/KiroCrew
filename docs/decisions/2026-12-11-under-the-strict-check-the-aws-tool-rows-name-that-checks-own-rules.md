# Under the strict check, the aws and Session Manager plugin rows name that check's own rules

Summary: With the strict provider-binary check on, a refused `aws` or Session Manager plugin, and a plugin whose folder is left off its children's PATH, are reported with that check's own rules (a `/usr/local/bin` path through no symbolic link, only root able to change it and every folder above it), set up by the administrator; what is accepted is unchanged (supersedes, in part, the 2026-12-10 left-off entry's next step under the strict check).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-11
Supersedes: 2026-12-10-an-accepted-session-manager-plugin-whose-folder-is-left-off-is-reported-with-that-folder.md (in part: "so the next step asks the computer's administrator to stop other accounts from changing that folder, and gives no command", under the strict provider-binary check only)

## Decision

With the strict provider-binary check on, a refused `aws` or Session Manager
plugin, and a plugin whose folder the gateway leaves off its children's PATH,
are reported with that check's own rules (a path in `/usr/local/bin` through no
symbolic link, and only root able to change the program and every folder above
it), set up by the computer's administrator; what is accepted stays as it was.

## Why

- The strict check refuses any path through a symbolic link and anything root
  alone cannot change. The step it showed told the user to install the program
  where only root can change it, which does not say which folder the gateway
  reads, and AWS CLI v2 is a bundle that a single copied file does not run.
- Under that check no other account is part of a left-off folder's refusal, so
  the left-off step from the 2026-12-10 entry
  (`2026-12-10-an-accepted-session-manager-plugin-whose-folder-is-left-off-is-reported-with-that-folder.md`)
  asks instead for root alone to change that folder, every folder above it and
  the `aws` and `session-manager-plugin` in it, with no symbolic links. That
  entry's decision holds; with the check off its wording is unchanged.
- Only the wording changes. No check, folder list or refusal is added or widened.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46308#issuecomment-7634990080 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46308 -- the issue, which keeps the
  macOS and separately started gateway cases this decision leaves open.
