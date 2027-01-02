# A command or script cron job's result goes to its `--channel` only under the job's own profile

Summary: A command job's clean output and a script job's `Done`/`Report` go to the job's `--channel` when the run started with no other destination, to the channel it started with, only while the job's own cron profile permits that service under `channels` and, for an app-created job, the app may send messages; a denial posts nothing more and is audited, `silent` posts nothing, and the failure alert keeps its delivery.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

A command job's clean output and a script job's `Done`/`Report` message are
posted to the job's `--channel` (in its thread when it has one) when the run
started with no `channel_type`/`target_id` destination, to the channel the run
started with, and only while the job's own cron profile permits that service
under `channels` (policy and profile, tightest wins, asked before each post)
and, for a job an app created, while that app may still send messages; a denial
posts nothing more there and is audited, a `silent` job posts nothing, the
dashboard still gets the result, and the cron failure alert keeps the delivery
it has, so nobody who gets failure alerts stops getting them.

## Why

- A job made with `--channel` and no other destination delivered its result to
  the dashboard bell only, while the channel the person named got nothing; a
  post that skipped the job's own cron profile would have let a job reach a
  service that profile refuses.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43655#issuecomment-7299611764 --
  the maintainer's decision and the rules of the change.
- https://github.com/kirodotdev/KiroCrew/issues/43655 -- the issue.
