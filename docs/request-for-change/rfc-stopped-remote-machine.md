---
title: A remote crew whose machine is stopped reads Stopped and is retried slowly
summary: "Nothing built; it changes no code. Answers [#46424](https://github.com/kirodotdev/KiroCrew/issues/46424), parked `tier:T3` pending a design. Verified at `ea3ebd8f19`: the proxy's stopped-machine reply sets no `TunnelStatus.error_code`, so self-heal runs its full ladder and diagnoses against the machine and the row reads Disconnected. Proposes an in-memory `machine_stopped` error code, roughly one self-heal dial every 5 minutes inside the existing 1 hour window with no token mint or diagnosis, a startup revive that stops dialing a non-chained crew once a dial reads that code (#55023 added the revive's later passes), and a Stopped row whose main button is Connect."
status: draft
author: neilieva
created: 2026-12-03
last-audited: 2026-12-28
audited-at: ea3ebd8f19
doc-pr: null
implementation-prs: []
tracking-issues: [46424]
supersedes: []
superseded-by: []
---

# RFC: Stopped remote machines

**Status:** draft. Nothing is built, and this document changes no code. It is the
design that [#46424](https://github.com/kirodotdev/KiroCrew/issues/46424)
(`tier:T3`, parked) needs before any code. The maintainer comment on that issue
named four things the change touches. This RFC answers each one in its own
section: the recorded state (§1), the reconnect schedule of self-heal (§2) and of
dashboard auto-connect (§3), the startup revive and the warm set (§4), and a
Stopped row for crews that are not cloud crews (§5). I checked every claim at
`upstream/main` `7197907309`, which includes
[#47290](https://github.com/kirodotdev/KiroCrew/pull/47290). I checked them
again at `ea3ebd8f19` by reading every change since then to the files this RFC
cites. Only [#55023](https://github.com/kirodotdev/KiroCrew/pull/55023), which
gave the startup revive retry passes, changed a claim, and §4 now follows it.
Citations name a file and a symbol.

## Summary

The ssh `ProxyCommand` of a remote crew can answer that the crew's machine is
stopped. When it does, the tunnel's status gets a new error code,
`machine_stopped`. The code lives in memory only, next to the error text that
already names the cause. The crew's saved record doesn't change. When a self-heal
rebuild reads the code, self-heal makes one ssh dial every 5 minutes inside its
existing 1 hour window. It skips the fast retries, the token mint and the
diagnosis. The startup revive stops dialing a crew once one of its dials reads
stopped. Dashboard auto-connect and the warm set keep their current rules,
because #43215's backoff already makes auto-connect a slow probe. The crew row
shows Stopped with the existing "start it, then Connect" advice, and its main
button becomes Connect instead of Diagnose. A chained crew, whose tunnel runs
through its parent, keeps today's handling.

## Motivation

### Current state

- **The reply is recognized and only reworded.** `_SshTunnel._exit_error` in
  `src/kiro_crew/instances/ssh_tunnel_manager_child.py` matches
  `_SSH_MACHINE_STOPPED_SIGNALS` (`ssh_tunnel_manager_child_text.py`) on an ssh
  exit of 255. It returns "the remote machine is stopped (start it, then
  Connect)" and sets no `TunnelStatus.error_code`
  ([#45738](https://github.com/kirodotdev/KiroCrew/pull/45738)). `diagnose`
  reads the same signal for its `_MACHINE_STOPPED_REASON`
  (`instances/diagnostics.py`,
  [#45875](https://github.com/kirodotdev/KiroCrew/pull/45875)).
- **An error code already reaches the row without a live tunnel.** A failed
  `connect()` keeps the tunnel's `error_code` in `_last_error_code`
  (`ssh_tunnel_manager_lifecycle.py`). `last_error_code` returns it only while
  `_last_error` still holds the same reason, and a successful connect or a
  disconnect clears both. `_status_for` (`dashboard/handlers_instances_gate.py`)
  sends it to the dashboard as `status.error_code`. The SSM classifier sets
  `SSM_START_SESSION_DENIED` this way
  ([#40508](https://github.com/kirodotdev/KiroCrew/pull/40508)), and
  `tunnelErrorSummary` (`website/src/pages/settings/remoteCrewTunnelError.tsx`)
  turns that code into a plain sentence.
- **The only stopped state on the crew record is owner intent.** The tunnel also
  has an internal `TunnelState.STOPPED` for a forward being torn down, which no
  row shows. `Instance.cloud_stopped` (`instances/registry.py`) is set by
  `mark_cloud_stopped` (`dashboard/handlers_cloud_paused.py`), which only the
  cloud crew Stop and Start route calls.
  [#36444](https://github.com/kirodotdev/KiroCrew/pull/36444) added it and
  listed "detecting a crew stopped outside the panel" as not a goal: only the
  panel's own Stop marks the row, and only Start clears it. `connect()` refuses
  the flag (`InstanceStoppedError`), and the startup revive,
  `selectAutoConnectTargets`, `useCrewWarmSet` and a self-heal run from the row
  all skip it.
- **Self-heal treats a stopped machine as a dropped link.** Self-heal is the
  gateway's own reconnect for a crew that was connected and dropped
  (`ssh_tunnel_manager_self_heal.py`). Since #47290, `_recover` runs
  `_recover_tiers` and resumes it when a connect that superseded it fails. Each
  `_recover_tiers` run checks the 1 hour window, then adds one to the crew's
  attempt count. It then tries
  tier 1 (rebuild the tunnel with the token it has) and, if that fails, tier 2
  (mint a new token over the same ssh path, then rebuild). A failed run waits
  `_recover_backoff_secs` before the next one: 1, 2, 4, 8, 16, then 30 s. This
  RFC calls that the ladder. After `max_recovery_attempts` (default 8) it
  schedules a diagnosis and tries again in `_GIVE_UP_RETRY_SECS` (300 s) with the
  count reset, so the ladder starts over. Once `_RECOVER_WINDOW_SECS` (1 h) has
  passed since the outage opened, it rewrites the error to "gave up reconnecting
  after 1h: ...", schedules one more diagnosis and stops. A diagnosis runs its
  own ssh probes (`instances/diagnostics.py` starts with `ssh <host> true`), and
  for a stopped machine it reaches the same `_MACHINE_STOPPED_REASON` the error
  already states.
- **Auto-connect already backs off.** Since
  [#43215](https://github.com/kirodotdev/KiroCrew/pull/43215),
  `website/src/lib/connectBackoff.ts` doubles the wait after each failed
  background connect, from one 60 s poll up to `CONNECT_BACKOFF_MAX_MS`
  (30 min). A person's own connect is never held back and clears the wait.
- **Failed auto-connects now feed self-heal.** Since #47290, a connect that fails
  while the crew's outage window is open leaves self-heal to run again from the
  crew's record (`_resume_if_superseding_connect_failed`, and the "runs from its
  record" branch of `_recover_tiers`).
- **The startup revive retries.** Since #55023, `_revive_intended_instances`
  (`dashboard/server_runtime/instances_lifecycle.py`) connects every crew with
  `was_connected` set that isn't disabled or cloud-stopped, then tries the ones
  that failed again, up to `instances.max_recovery_attempts` passes in all
  (default 8). `_instances_startup` passes that cap and
  `recover_backoff_max_secs` in. The wait between passes doubles from 1 s up to
  the backoff cap, about 90 s in all at the defaults. A connect that returns any
  state other than connected or disconnected counts as failed, whatever its
  cause, and so does a connect that raises anything but the error for a
  removed, disabled or cloud-stopped crew.
- **Only cloud crews have a Stopped row.** `RemoteCrewPanelCrewRow.tsx` shows
  `state: 'stopped'` only when `isCloud && inst.cloud_stopped`. Any other row in
  `error` is `failing`: it reads Disconnected with a "Can't connect" badge, its
  main button is Diagnose, and "Why" shows the tunnel error.
  `InstanceTunnelStatus.state` in `website/src/api/client/instances.ts` already
  allows `'stopped'`.
- **The warm set** (`website/src/hooks/useCrewWarmSet.ts`) is the short list of
  recently opened crews the dashboard keeps connected. Auto-connect targets only
  crews in it (`useAutoConnectInstances.ts`).

### Problem

A machine stopped outside Kiro Crew looks like a broken connection. In #46424 I
reported a crew whose machine was stopped. It logged a new tunnel 275 times in
3.5 hours, and its row never said Stopped. Those logs have rotated out, so I
can't confirm which caller made most of the attempts. #43215 has since cut the
dashboard's share. Self-heal still runs its full ladder and its diagnoses against
a machine that can't answer. Each gateway start also dials it up to 8 times in
about 90 s (#55023). The row still shows an error.

## Goals

- The row says Stopped and tells the person what to do.
- The gateway stops spending fast retries and diagnoses on a machine it knows is
  stopped.
- A machine started outside Kiro Crew still comes back on its own, as it does
  today, with one new exception. Self-heal brings it back within the hour, and
  auto-connect does after that while a dashboard is open. The exception is a
  gateway start: once a startup revive dial reads stopped, a machine started
  after it waits for auto-connect or a Connect (§4). With no dashboard
  open, nothing dials it until the next gateway start. Today a gateway with no
  dashboard open also stops retrying after the hour. This RFC accepts the first
  gap and leaves the second as it is.
- A revert undoes the whole change. It adds no field to `instances.json` and no
  setting.

## Non-goals

- Starting the machine. A provider that made the crew can already draw its own
  Start through `getCrewRowActions`. This RFC adds none.
- Any change to `cloud_stopped`, its routes or its row.
- Other proxy replies or other providers' wording. Only the reply that
  `_SSH_MACHINE_STOPPED_SIGNALS` matches today is covered.
- The 1 hour self-heal window and the 30 minute auto-connect cap.
- A chained crew whose parent's machine is stopped. It keeps today's error and
  retries, and the parent's row shows Stopped.
- Restarting a remote gateway whose host is up (#39180).

## Design

### 1. The recorded state: an error code, not a record field

`_exit_error` sets `self.status.error_code = MACHINE_STOPPED` on the branch that
returns the stopped message. `MACHINE_STOPPED` is `"machine_stopped"`, defined
next to `SSM_START_SESSION_DENIED`, and it is set the same way `_ssm_exit_error`
sets its own code. `start()` already clears `error_code` when a tunnel starts and
when it connects, so a new attempt never inherits an old code.

The proxy prints its line only when ssh dials, so the code appears on a connect
or on a self-heal rebuild. A tunnel that was up when its machine stopped usually dies
with ssh's own "Connection closed", which is a transport drop. So the first
recovery after that starts as today, and the code shows up on its tier-1
rebuild.

The dashboard sees the code on both paths with no new plumbing. A failed
`connect()` drops its tunnel and keeps the code in `_last_error_code`, which
`_status_for` serves. A failed self-heal rebuild leaves its tunnel tracked in
ERROR (`_rebuild` installs the tunnel before `start()`), and `_status_for` serves
that tunnel's `to_dict()`, which includes `error_code`.

Chained crews are left out. A chained crew's forward dials its parent's host
(`_resolve_chained_transport` in `ssh_tunnel_manager_transport.py`), so a stopped
line there is about the parent's machine, and the parent's row shows Stopped once
the parent's own tunnel reads it. The tunnel child doesn't know it is chained, and it classifies an exit in two
places through `_exit_error`: a failed start (`_failed_on_child_exit`) and a monitored
exit (`_monitor`). Clearing the code after each of those would leave a short
window in which `_status_for` serves it. So the code is not cleared. Instead the
three readers ignore it for a chained crew: the self-heal rule (§2) applies only
when `params.is_chained` is false, the startup revive rule (§4) only when the
crew's `via_instance_id` is empty, and the row (§5) only when
`inst.via_instance_id` is empty, which the row already reads as `reportedOnly`.
A chained crew keeps today's error text, today's row and today's retries.

The crew record (`Instance`) gets no new field, for these reasons:

- The state is a reading, not intent. It holds until the next attempt says
  otherwise, and the existing retention already ends at that point. A success or
  a disconnect clears it, and a failure with a different reason replaces
  `_last_error`, which hides the old code.
- A saved flag would need something to clear it after a gateway restart, and the
  machine may have been started while the gateway was down. #36444 could save
  `cloud_stopped` because its own Start clears it. Nothing clears a reading.
- `CONTRIBUTING.md` counts a new on-disk format as a one-way door. A revert
  undoes an in-memory code.

### 2. Self-heal

The main rule lives in `_recover_tiers`, right after tier 1, before
tier 2 starts, when tier 1 ran (`skip_tier1` is false), its `_rebuild` returned
no tunnel, and `params.is_chained` is false. A failed `start()` in `_rebuild`
leaves its tunnel installed (`_rebuild` stores it in `_tunnels` before `start()`,
and the comment on tier 2's mint store in `_recover_tiers` says tier 2 relies on that). `_rebuild` returns outside the lock, so the rule takes
the lock again. It goes on only when the generation still reads `epoch + 1` (the
one tier 1 installed) and a tunnel is tracked. Then it reads that tunnel's
`status.error_code`. When the code is `machine_stopped`, three things happen:

- The run stops there and doesn't go on to tier 2. A stopped machine costs one
  ssh dial per run, not a dial plus a token mint.
- The crew's attempt count is cleared (`_recover_attempts.pop`), as the cap
  branch does.
- `_retry_recovery(instance_id, _GIVE_UP_RETRY_SECS)` schedules the next run
  300 s out instead of on the ladder.

If the generation moved or no tunnel is tracked, a connect or disconnect landed
in between. The rule then does nothing, and the run goes on to tier 2 as today,
where tier 2's own generation check (the `epoch + 1` check before its mint store in `_recover_tiers`, or `_rebuild`'s own check for a crew with no mint) stands it down.

The rule covers both ways a run starts. A run that found a tracked tunnel and a
run from the crew's record (#47290) both reach tier 1, and `_rebuild` installs a
tunnel either way. Only an ssh tunnel can carry the code, because SSM failures go
through `_ssm_exit_error`. `skip_tier1` can only be set when a resolver target
(`asg:` or `param:`) moved the forward (the `found is not inst` branch of `_recover_tiers`), and resolver
targets exist only on the `ssm` connection method. So an ssh crew always
reaches this check after tier 1.

The cap check runs before tier 1. Once a run reads stopped, the count restarts
from zero, so later stopped runs never reach the cap. A crew whose count was
already at the cap when its machine stopped takes the cap branch before it
dials. That branch already resets the count and waits 300 s. The one change
there is that it skips its diagnosis while the crew reads stopped, using the
same check as the window's end below. So a stopped crew never schedules a
diagnosis.

Every other failure keeps today's path. A token mint that fails, or a resolver
lookup that names no single instance, retries on the ladder. A transport the
validator refuses aborts the run. None of them read a code left by an earlier
attempt. The exit seam
(`_on_tunnel_exit`) is unchanged. It schedules on the ladder, and the run it
schedules reads the code after its own tier-1 rebuild, so the seam needs no
rule of its own. #47290's resume after a failed connect is unchanged too. It
schedules its next run on the ladder. Unless the window has closed by then, that
run dials once, reads the code and moves to the 300 s step. When the machine starts and a rebuild then fails for
another reason, the count starts again from zero and the ladder applies.

At the window's end, `_recover_tiers` keeps today's behavior: it rewrites a
tracked tunnel's error to "gave up reconnecting after 1h: ..." and leaves
`error_code` as it is, because the row picks its look from the code alone. A
run from the record has no tracked tunnel, so it rewrites nothing, as today. The
one change is that it skips the final diagnosis while the crew reads stopped.
"Reads stopped" is one small check, shared with the cap branch: the crew isn't
chained, and its code is `machine_stopped`. The code comes from the tracked
tunnel when one is tracked, otherwise from `last_error_code`
(`ssh_tunnel_manager_lifecycle.py`). This fallback is new. Today nothing reads the retained
code in self-heal.

After the window, with no dashboard open, nothing probes the crew. A tracked
ERROR tunnel keeps its code, so the row still reads Stopped until a dashboard's
auto-connect or a Connect tries again. That is today's gap with a different
label, and it is out of scope.

The result is about one ssh dial every 5 minutes until the window ends recovery,
about 12 runs, with no self-heal token mints and no diagnoses. Dashboard
auto-connect keeps its own attempts (§3). Today the same hour of self-heal runs
rounds of up to 8 ladder attempts, with a mint after most failed rebuilds and a
diagnosis at the end of each round.

I keep the window rather than extend it. A stopped machine can stay stopped for
days, and past the hour the dashboard already probes it (§3). The window's length
is a bound the maintainers set, and this issue doesn't need it changed.

### 3. Dashboard auto-connect

Auto-connect stays as it is. #43215's per-crew backoff is already the slow probe
this case needs. A crew that keeps failing is tried at polls 0, 1, 3, 7, 15 and
31 (one poll a minute), then every 30 minutes. A tab click, Retry or Connect in
Settings tries it at once. While the self-heal window is open, a failed
auto-connect also hands the crew back to self-heal (#47290), which then follows
§2. After the window ends, a later `connect()` stops the old ERROR tunnel and
starts a new one (the tracked-but-not-connected branch of `connect()`), so this probe brings the crew back
when the machine starts. A separate schedule for `machine_stopped` would add a
second backoff table for one error code, and the existing table already waits
30 minutes between attempts after the sixth failure in a row.

### 4. Startup revive and warm set

The startup revive gets one rule. The warm set stays as it is.

- **Startup revive.** The first pass of `_revive_intended_instances` still
  makes one dial to every intended crew that isn't disabled or cloud-stopped.
  With no saved state there is nothing to skip on, and that dial is how the
  gateway learns the machine is still stopped. If someone started it while the
  gateway was down, the crew comes back.

  The new rule covers a connect that returns a status whose `error_code` is
  `machine_stopped`, for a crew that isn't chained. The revive leaves that crew
  out of `failed`, logs that its machine is stopped and doesn't dial it in a
  later pass. It reads `via_instance_id` from `registry.list()` to tell whether
  a crew is chained. A chained crew with the code keeps the passes, as in §1.
  Every other result keeps today's handling: a failure that lands in `failed`
  gets the later passes, and a removed, disabled, cloud-stopped or disconnected
  crew stops as it does now.

  The passes are there for a cause that clears on its own a minute after the
  gateway starts, such as an SSH agent or a short-lived SSH certificate that
  isn't ready yet. The stopped reply reports the machine's state, which this
  host can't change by waiting. Without the new rule, each remaining pass would
  get the same answer unless someone starts the machine during a wait.

  A failed startup connect pops its tunnel and opens no outage window, so
  self-heal doesn't run for it and §2 doesn't apply. #47290 leaves this path out
  on purpose. Once a revive dial reads stopped, the crew's only retry is
  dashboard auto-connect, and only while the crew is in the warm set. A crew
  still failing after the last pass is in the same place today. So a machine
  started after the stopped dial waits for that probe or a Connect. With no
  dashboard open, nothing dials it until the next gateway start, whose revive
  dials it again because the failed connect left `was_connected` set.
- **Warm set.** `useCrewWarmSet` lists the crews auto-connect may target. Leaving
  a stopped crew out would end the dashboard probe from §3, so a machine started
  outside Kiro Crew would wait for someone to click Connect. Today it comes back
  on its own, and the maintainer comment names that as current behavior. A
  stopped crew holds a warm slot the same way any crew with a failing connect
  does today.

`cloud_stopped` is skipped in both places because it records something else. The
owner stopped the machine from this panel, and the panel's Start clears it. Here
the gateway only saw a reply, and it can't see the machine start.

### 5. The row

In `RemoteCrewPanelCrewRow.tsx`, a new `machineStopped` value is true for a row
that isn't disabled, cloud-stopped or chained (`reportedOnly`), whose
`status.state` is `error` and whose `status.error_code` is `machine_stopped`.
For such a row:

- `failing` is false. `shownStatus` becomes `state: 'stopped'` with `error`
  cleared, as the cloud-stopped case does (`StatusBadge` would otherwise
  print the raw error). The badge uses the existing "Stopped" label, with no
  "Can't connect" badge.
- The main button is Connect, not Diagnose. With `failing` false and the row not
  connected, the existing `main` chain already lands on `'connect'`, so the chain
  needs no new arm. Diagnosis would only repeat the cause, and Connect is what the
  advice asks for. This is the one visible change to the button.
- "Why" still shows. The detail row's condition today is
  `failing || cloudStopped || awaitingSignin`, with the sign-in hint as the last
  arm. `machineStopped` joins the condition and gets its own arm right after
  `failing` (the two never hold together). It renders `TunnelErrorWhy`, and
  `tunnelErrorSummary` gets one new case: "This crew's machine is stopped. Start
  it, then Connect."
- The raw proxy line stays in the details. `RawTunnelError` labels its toggle
  with `show_aws_error`, which fits only the SSM code. So it takes an optional
  label that defaults to `show_aws_error`, and only this case passes a generic
  "Show the full error".

That is two new catalog keys, in every shipped locale, as #36444 did for
`cloud_stopped_note`. No Start is added (non-goals).

The Stopped label today means the owner stopped a cloud crew from its menu, and
its button is Start. Here it means the gateway saw the machine stopped, and the
button is Connect. I checked `docs/decisions/` and no record covers the crew
row's Stopped label or its Diagnose button, so reusing the label changes no
recorded decision.

## Backwards compatibility

Compatible. `status.error_code` gains one value, and a client that doesn't know
it shows the error text as today. Record fields, routes, settings and status
codes stay the same. It removes nothing.

## Testing

- Backend, in the style of `test/test_instances_stopped_machine_error.py`, where
  a fake ssh prints the stopped line and exits 255:
  - A first connect carries `error_code == "machine_stopped"`.
  - Self-heal: a tier-1 rebuild that reads stopped skips tier 2 (no mint),
    clears the count and schedules the next run 300 s out with no diagnosis.
    That holds for a run from the crew's record too. A crew already at the cap
    when its machine stopped takes the cap branch with no diagnosis.
  - A chained crew's rebuild that reads stopped takes tier 2 and the ladder, as
    today.
  - A connect that lands between tier 1 and the rule's lock leaves the rule
    doing nothing.
  - A token-mint failure after a stopped reading uses the ladder. A later
    rebuild that fails for another reason uses the ladder from zero. At the
    window's end no diagnosis runs while the crew reads stopped.
  - A later healthy connect clears the code.
- Startup revive: once any pass reads stopped for a crew that isn't chained,
  the crew isn't dialed in a later pass. Tests cover a stopped result on the
  first pass, and one on a later pass after a different first-pass failure. A
  chained crew with the code, and a crew with another failure that lands in
  `failed`, get today's passes.
- Frontend: a non-cloud row with that code reads Stopped, has no "Can't connect"
  badge, offers Connect, and shows the new sentence and the generic details
  label. A cloud-stopped row is unchanged. A chained row with the code, and a
  row with another code, still read Disconnected with Diagnose.
- `docs/system-specs/modules/instances.md` §4 item 4 gets the code and the
  self-heal rule, and the "Startup revive" paragraph of §4 gets the revive
  rule. §13 ("The SSM connection method"), the only place a spec names
  `ssm_start_session_denied` today, is not changed.

## Security considerations

None. The change reads an error the tunnel already classifies, adds no route,
no stored data and no new process, and its self-heal and startup revive paths
make fewer ssh calls than today.

## Alternatives considered

- **A saved `observed_stopped` field** (the issue's first suggestion). Rejected in
  §1: nothing can clear it reliably, and it makes the change a one-way door.
- **Skipping the crew's first startup dial, or leaving it out of the warm set,
  like `cloud_stopped`.** Rejected in §4: the crew would no longer come back on
  its own. The design skips only the revive's later passes, after a dial reads
  `machine_stopped`.
- **Probing past the 1 hour window.** Rejected in §2: auto-connect already covers
  that time, and the window isn't this issue's to change.
- **A separate auto-connect schedule for the code.** Rejected in §3.
- **Keeping the code off chained crews** by passing a chained flag into the
  tunnel child, or by clearing the code wherever a chained tunnel fails. Rejected
  because the flag changes the tunnel's constructor and the test fakes built on
  it, and the clears would have to cover a failed start and a monitored exit and
  still leave a short window. All three readers can already tell the crew is
  chained.

## Open questions

None block the design. The two sentences in §5 can change in review.

## Rollout

One pull request: the code in `_exit_error`, the self-heal rule, the revive rule,
the row case and keys, the tests and the spec update.
