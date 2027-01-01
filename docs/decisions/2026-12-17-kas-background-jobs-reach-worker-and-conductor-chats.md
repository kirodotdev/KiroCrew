# KAS background jobs reach worker and conductor chats

Summary: With the `kas_background_jobs` preview on, dispatched worker and conductor chats get KAS background jobs like a plain chat; Bot and channel sessions stay off. Replaces decision 16 of `rfc-crew-background-jobs.md`.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

With the `kas_background_jobs` Feature Preview on, a dispatched worker (`kirocrew-worker`) and a conductor get KAS background jobs as a person's plain dashboard chat does (`agent_sdk/background_tasks.chat_kind`, `JOB_CHAT_KINDS`). Bot chats and messaging-channel sessions stay off, each as a named kind, until a change for that path lands; model cron runs and `spawn_run` sub-agents get jobs only through their own path (`run_reads_jobs`). The preview stays off by default.

## Why

- It replaces decision 16 of `docs/request-for-change/rfc-crew-background-jobs.md` (jobs are for plain chats; v1 leaves them off in conductor mode), a design-record decision with no entry here.
- Workers and conductors run most long builds and test suites; without jobs they hold their turn for the whole run.
- Decision 16 asked that a session owning a running job first count as live in `is_stale` and `item_liveness`. The `background_job` session activity does that, and the work ledger refuses `done` while a job runs.
- This is a new ability for conductors, which `2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md` says needs an explicit owner decision: this is that decision. A conductor's job works as a worker's does and adds no tool.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/40712#issuecomment-7829643091 -- the maintainer decision, stated on the tracking issue.
- https://github.com/kirodotdev/KiroCrew/issues/40712 -- the tracking issue.
- `docs/request-for-change/rfc-crew-background-jobs.md` -- the design record.
