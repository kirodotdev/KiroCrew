# A build may register the harness of background turns, and harness-parity allows that one seam

Summary: A build may register a policy that picks the harness its `kirocrew-lite` background turns run on, even off a Kiro CLI pick; the public core registers none, and `harness-parity` lists `background_backend_for` under Allowed.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-10

## Decision

A build may register a policy through `background_backend.register_background_backend_policy` that picks the harness its `kirocrew-lite` background turns run on, even when that moves a Kiro CLI pick's background sessions onto another harness; the public core registers none, and the `harness-parity` rule lists `background_backend_for` under Allowed for that reason.

## Why

- The maintainer's comment: "accepted. A build may register a background-harness choice for kirocrew-lite turns through this seam, and public builds register none."
- He asked for the Allowed entry by name: "naming `background_backend_for` and the reason (an edition-registered background harness, none in public builds)."
- With no policy registered every background session reaches the one selection gate as before, so the Kiro CLI construction path does not change.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/50586#issuecomment-7596223617 -- the maintainer's decision on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/50586 -- the pull request that adds the seam, the Allowed entry and this entry.
- https://github.com/kirodotdev/KiroCrew/issues/50523 -- the issue: background turns (memory consolidation, chat titles) stopped for people on Kiro CLI.
