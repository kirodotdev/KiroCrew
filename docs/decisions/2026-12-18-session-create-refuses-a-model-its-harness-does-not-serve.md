# session_create refuses a model its harness does not serve

Summary: `session_create` and `work_dispatch` refuse an explicit `model` the child's harness does not serve (`model_rejected`, no session opened), drop a profile-copied model that fails the same check, and store a Kiro CLI alias as the harness's own id; with no cached model list, on Claude Code, or for an id the model registry knows, the id is accepted as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

`session_create`, and with it `work_dispatch`, judges a model id with the check
`session_set_model` runs: an explicit `model` the child's harness does not serve is refused
with `model_rejected` and no session is opened, a model copied from a Bot's profile that fails
the check is dropped, a Kiro CLI alias is stored as the harness's own id, and with no model
list cached, on a Claude Code harness, or for an id the model registry knows, the id is
accepted as before.

## Why

- A create stored such an id as the child's pin and answered with it, while the child's first
  turn left it unsent and ran the harness's default model; only a notice in the child's
  transcript said so.
- `session_set_model` already refuses such an id with `model_rejected`, and `spawn_run` stops
  with `model_unavailable`, so the three ways an agent names a model for other work agree.
- A stale profile pin is dropped rather than refused, so it never stops a Bot's workers.
- The accepted cost: against a cached list older than the harness, a newly released id is
  refused until a session on that harness refreshes the list.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55229#issuecomment-7838377695 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55229 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/54730 -- the same check for `session_set_model`.
