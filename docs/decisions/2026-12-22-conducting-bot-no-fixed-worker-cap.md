# A Bot whose workers conduct has no fixed limit of 4: Workers at once 0 sets no limit

Summary: A Bot's `Workers at once` of 0 sets no limit of its own whether or not its workers conduct; an owner-set number is used as is and no fixed number stands in for 0 (supersedes, in part, the 2026-11-22 entry's "4 when the owner has set none").
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-22
Supersedes: 2026-11-22-a-bots-owner-can-let-its-workers-conduct.md (in part: "while the switch is on, `Workers at once` always applies, 4 when the owner has set none"; the rest of that entry stands)

## Decision

A Bot's `Workers at once` (`agents.<name>.max_workers`) of 0 sets no limit of
the Bot's own whether or not its `worker_conducts` switch is on; a number the
owner sets is used as is, and no fixed number stands in for 0.

## Why

- The owner, in the owner's words: "我觉得靠这个value 4是没有意义的。。。。资源管理不该是这么控制"
  (the fixed 4 is meaningless; resource management should not be controlled
  this way).
- The owner, confirming the change: "去掉这个奇怪的逻辑，回退到不设限制"
  (remove this odd logic, go back to no limit).
- Known gap, stated when the decision was made: with no owner limit, the
  `session_create` children of a conducting worker are bounded by
  `session.max_per_creator` (50 per direct creator), `MAX_LIVE_SLOTS` (500),
  the create rate limit (20 per 5 minutes per caller) and the two-level
  lineage. The host-memory CRITICAL refusal and the 32-open-item bound apply
  only through `work_dispatch`. Gating `session_create` on host memory is
  separate follow-up work.

## Evidence

- `docs/request-for-change/rfc-bot-workers-conduct.md`, "Amendment 2026-12-22".
- https://github.com/kirodotdev/KiroCrew/pull/57094#issuecomment-7961023095 --
  the maintainer's restatement of the decision, on the pull request that adds
  this entry.
