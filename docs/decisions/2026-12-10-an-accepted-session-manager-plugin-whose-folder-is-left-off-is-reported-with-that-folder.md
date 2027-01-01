# An accepted Session Manager plugin whose folder the gateway leaves off its children's PATH is reported with that folder and why

Summary: A Session Manager plugin the gateway accepts but whose folder it leaves off the PATH it gives its aws and ssh children is reported with that folder and why; the checks that turn Launch on and that start a connect still count it as installed.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-10

## Decision

A Session Manager plugin the gateway accepts but whose folder it leaves off the
PATH it gives its aws and ssh children is reported with that folder and why; the
checks that turn Launch on and that start a connect still count it as installed.

## Why

- The provenance check accepts the plugin file, while the children look the plugin
  up by name on a PATH that leaves out a folder the directory check refuses (one
  every account can write, for example) or one that holds another refused tool.
  Every check said "found", and the connect then failed with a line about the PATH
  or an install step for a plugin that is installed.
- Only the report changes. What is accepted, offered or started stays as it was,
  so the next step asks the computer's administrator to stop other accounts from
  changing that folder, and gives no command.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46308#issuecomment-7570405310 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46308 -- the issue, which keeps the
  cases this decision leaves open.
- https://github.com/kirodotdev/KiroCrew/pull/46274 -- the withdrawn pull request
  that pointed these cases at the issue.
