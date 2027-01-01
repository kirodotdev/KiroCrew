# `kirocrew kas whoami` names the profile ARN the vault holds in its text output

Summary: `kirocrew kas whoami` prints the profile ARN the vault holds as a `profile:` line after the `start URL:` line; its `--format json` document is not changed by this decision.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision
`kirocrew kas whoami` prints `  profile:   <ARN>` after the `start URL:` line whenever the vault holds a profile ARN.

## Why
A person on a host with no dashboard needs to see which Kiro profile, and so which credit pool, the vault signed in with, and a text line answers that from a shell or in a bug report. It is the smallest change that meets the need. The `--format json` document is not changed by this decision; a `profileArn` key there is left for when a script needs it.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/43504
- https://github.com/kirodotdev/KiroCrew/issues/43504#issuecomment-7240028165
