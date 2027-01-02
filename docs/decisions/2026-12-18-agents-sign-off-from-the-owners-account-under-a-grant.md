# An AI agent may sign an override or a Sensitive Change record from its owner's account, labelled as an agent sign-off under the owner's recorded grant

Summary: An AI agent may post an `/ai-review override` of any class or a Sensitive Change record from its owner's account only with the `agent-signoff` marker naming that account and linking the owner's grant entry; the record says "agent sign-off", fork pull requests and lane `all` are refused, and an agent sign-off is never an approval.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

An AI agent may post an `/ai-review override` of any class, security class
included, or a Sensitive Change review record from its owner's own account,
only when the comment carries the `agent-signoff` marker naming that account and
a link to the owner's grant entry under `docs/decisions/`; the record then says
"agent sign-off", and an agent sign-off is never an approval.

## Why

- The owner's request, 2026-12-18: "安全类 override 和 Sensitive Change 签核按规定可以代发"
  (security-class overrides and Sensitive Change sign-offs may be posted on
  an owner's behalf, under the rules).
- The owner's revision the same day: "不建 Agent APP，我的意思是 Agent 能够代替人来签字
  不是要单独建一个 APP" (no separate agent App; an agent signs in a person's
  place).
- An agent that posts from the owner's account with no label makes the record
  say the owner decided in person, which is false. The marker keeps the record
  true, and the grant entry puts the owner's permission on record first.
- Everything else stays as it was: another maintainer's approval is still
  required to merge, fork pull requests and lane `all` are refused for an
  agent sign-off, and a comment without the marker is a person's own record,
  judged exactly as before.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55619 -- the first ruling.
- https://github.com/kirodotdev/KiroCrew/issues/55619#issuecomment-7860607348 --
  the revised ruling and the design.
