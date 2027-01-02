# AI agents may sign off overrides and Sensitive Change records for @bolichen97

Summary: @bolichen97 grants agent sign-off for that account (`Agent sign-off grant: @bolichen97`).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

Agent sign-off grant: @bolichen97

## Decision

An AI agent working for @bolichen97 may post, from that account, an
`/ai-review override` of any class or a Sensitive Change review record, as a
labelled agent sign-off that links this entry.

## Why

- The owner's request, 2026-12-18: "安全类 override 和 Sensitive Change 签核按规定可以代发"
  and "不建 Agent APP，我的意思是 Agent 能够代替人来签字 不是要单独建一个 APP".
- The `Agent sign-off grant:` line above is what the override handler and
  Sensitive Change Review read; the rules are in
  `2026-12-18-agents-sign-off-from-the-owners-account-under-a-grant.md`.
- The grant adds no authority: the account already holds it. It only lets the
  record say that an agent, not the owner in person, posted it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55619#issuecomment-7860607348 --
  the owner grants agent sign-off for @bolichen97.
