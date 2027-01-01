# Approve for me is on by default on non-LTS builds where no `approval_modes` rule refuses it

Summary: On every non-LTS (`oss`) build, Approve for me is permitted unless an installed `approval_modes` rule refuses it (no policy, or a policy with no `approval_modes` rule, permits it); the LTS edition keeps its default-deny
Decided by: Joe Guo (iamwhatever), maintainer
Date: 2026-12-08

## Decision
On every build whose edition is `oss` (every build not stamped LTS by `edition.py`, source checkouts and downstream builds of this core included), the `approval_modes` policy permits Approve for me (`approve_for_me`) unless the installed rule refuses it. That covers a host with no security policy and a host whose installed policy has no `approval_modes` rule. An installed `approval_modes` rule answers it as it answers any mode: an `allow` list that leaves it out denies it, a `deny` list that names it denies it, a `deny` list that leaves it out (for example `{"mode": "deny", "deny": ["yolo"]}`) permits it, and a rule that cannot be read denies it. The LTS edition keeps its default-deny: only an `allow` list that names `approve_for_me` turns it on.

## Why
Approve for me was built for people running their own Kiro Crew, who have no governance policy and could not use it at all under the earlier default-deny. A managed fleet runs the LTS edition, which is unchanged. Scoping the default to "no `approval_modes` rule" rather than "no policy at all" lets a policy that governs only other scopes leave approval modes to their defaults, the same way it already does for Trust. Only the policy verdict changed: the KAS backend, engine version, person-driven dashboard chat and Crew's per-call checks still gate every approval.

## Evidence
- https://github.com/kirodotdev/KiroCrew/pull/49694#issuecomment-7542831171 (the owner decision)
- https://github.com/kirodotdev/KiroCrew/pull/49694 (the review that asked to settle the scope; the owner chose "no `approval_modes` rule")
- https://github.com/kirodotdev/KiroCrew/issues/49667
