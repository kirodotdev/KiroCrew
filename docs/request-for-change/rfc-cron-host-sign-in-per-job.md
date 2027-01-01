---
title: Each scheduled job says whether it waits for the host sign-in
summary: "Each scheduled agent job carries `wait_for_host_sign_in` (default true), which says whether it waits for an edition's host sign-in. On main since [#54918](https://github.com/kirodotdev/KiroCrew/pull/54918)."
status: implemented
author: buluoray
created: 2026-12-17
last-audited: 2026-12-18
audited-at: 7fda60e4a8
doc-pr: 54895
implementation-prs: [54918]
tracking-issues: [54407]
supersedes: [rfc-cron-host-sign-in-option.md]
superseded-by: []
---

# RFC: Each scheduled job says whether it waits for the host sign-in

- Status: implemented by #54918. Accepted 2026-12-17: the maintainer buluoray decided it after
  reviewing the one-switch design of
  [rfc-cron-host-sign-in-option.md](rfc-cron-host-sign-in-option.md): whether a
  job needs the host sign-in differs per job, so one switch for all jobs is the
  wrong shape, and the agent that creates a job knows what the job calls. This
  document supersedes that one, of which nothing shipped. The decision is recorded
  in [#54407](https://github.com/kirodotdev/KiroCrew/issues/54407#issuecomment-7818106187). Claims about today's code were checked at `bb11d2839a`
  (main).
- Built on main from #54918 (`9b5ddffc62`), checked at `7fda60e4a8`:
  `CronJob.wait_for_host_sign_in` (`cron_service/model.py`), the `cron_add` and
  `cron_update` parameter offered only when `preflight.has_host_sign_in()` is
  true, `wait_for_host_sign_in=false` in `cron_list`, the held notice that names
  the field, the job form's switch (`website/src/components/JobForm.tsx`) and the
  held row (`website/src/pages/ScheduleHostSignInHeld.tsx`). The shipped copy
  differs from §3: the row's note is the form's line "Without the sign-in, steps
  that use it fail.", its button reads **Never wait for sign-in**, and the note
  has no close button. §1 describes the code before #54918.
- Author: buluoray
- Issue: #54407

## 1. Today

On an edition whose tools sign in with the host's own credential,
`IdentityProvider.credential_freshness()` says when that credential has
expired. Before a scheduled agent turn starts, the cron callback asks it
(`slack/gateway_runtime/cron_fire.py::_awaits_host_sign_in`, for a message job
and for a bot's goal check-in or stale-wake tick). An expired answer leaves the
run unstarted and tells the owner the edition's remedy once per wait
([learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md)).

Every scheduled agent job waits, also one that calls no tool needing the
sign-in. A user reported that every morning job is held after an overnight
lapse, though the jobs use no such tool. The model call does not use the host
sign-in, so those jobs would have run.

## 2. Decision

One field per job, `CronJob.wait_for_host_sign_in`, boolean, default `true`.

| Value | A scheduled run while the host sign-in reads expired |
|---|---|
| `true` (default, and every existing job) | Waits, as today. Notice, history rows and one-shot retry unchanged. |
| `false` | Starts. A tool that needs the sign-in fails inside the run with its own error. |

- **Who sets it.** The agent that creates the job, through `cron_add` and
  `cron_update`. The tool description tells the agent to set it false when the
  job calls no tool that needs the sign-in. Omitted, the job waits.
- **Where it is offered.** Only on an edition with a host sign-in:
  a new helper, `preflight.has_host_sign_in()`, is true when
  `credential_freshness()` gives
  any reading (the public default gives `None`). The public edition's tools,
  rows and forms never show it. No new seam.
- **A person can change it** on the job's form, and on the row of a job whose
  last run was held, which says the job waits for the sign-in and offers one
  control: Don't wait on this job. A hold shows as a waiting badge, not a red
  failure. The row's Run button already starts a held job.
- **An agent can fix it.** `cron_list` shows `wait_for_host_sign_in=false` on a
  job that has it, and a held run's notice names the field and `cron_update`,
  so an agent asked why a job did not run can turn the wait off.
- `_awaits_host_sign_in` reads the job's field before it asks the edition. No
  global key. Manual Run, command and script jobs are unchanged.

## 3. What the person sees

| Case | Today | Field true (default) | Field false |
|---|---|---|---|
| Job uses no sign-in tool, sign-in expired | `Not run` | `Not run`, row: waiting badge + Don't wait | Runs |
| Job calls a sign-in tool, sign-in expired | `Not run` + remedy | Same | Runs; that tool fails with its own error |
| Sign-in valid | Runs | Runs | Runs |
| Public edition | Runs; nothing shown | Same | Same |

Copy (English; the maintainer's to change):

- Row badge: **Waiting for sign-in**
- Row note: "This job waits for this computer's sign-in. Run starts it now." with
  a close button and **Don't wait on this job**.
- Job form: **Wait for this computer's sign-in** — "A run waits while the
  sign-in has expired. Turn off if the job uses no tool that needs it."

## 4. Options weighed

| Option | Why not |
|---|---|
| One gateway-wide switch (the superseded RFC) | Whether a job needs the sign-in differs per job. |
| Learn it per job from the tools a run calls | Needs a new seam naming the edition's servers, and misses the sign-in used through a shell or a skill. More code for a fact the creating agent already has. |
| Hold only when the job's agent mounts a sign-in server | The default agent mounts one, so it holds every job, as today. |

## 5. Known limits

- An agent may leave the field true for a job that does not need the sign-in;
  the job then waits as today, and the row and notice say how to turn it off.
- An agent may set it false for a job that does need the sign-in; the run then
  fails at that tool, as before the hold.

## 6. Tests

- `test/test_cron_host_sign_in_hold.py`: a job set to false starts on an expired
  sign-in without asking the edition; a job that says nothing waits, and its
  notice names the field.
- `test/test_cron_host_sign_in_per_job.py`: the tools offer the field only on an
  edition with a host sign-in; the store keeps it and reads a job saved before
  it as true; an update changes it only when named; `cron_list` shows it.
- `website/src/pages/ScheduleHostSignInHeld.test.tsx`: the held row's note,
  its Don't wait control and its close.
- Proof on a scratch gateway with a stand-in edition whose sign-in reads expired:
  a job created with the field false starts, one created without it is held,
  and `cron_update` flips each.
