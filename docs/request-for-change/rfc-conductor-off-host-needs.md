---
title: Conductor off-host needs — the gateway checks what a dispatch wave needs beyond this host, and the conductor holds lines whose need is short
summary: "Nothing on main. Answers [#54955](https://github.com/kirodotdev/KiroCrew/issues/54955): `resource_status` takes an optional `needs` list (a work tree's disk, a pod's health, GitHub quota, CI queue, AWS credentials, a network host), each checked by the gateway under the calling session's sandbox tier and egress policy, one read-only check and one line each, and the conductor's `host_health` rule holds the lines whose need reads short, unreadable or refused. The tool-server implementation [#54968](https://github.com/kirodotdev/KiroCrew/pull/54968) is a draft."
status: draft
author: zejiangg (drafted with an agent session)
created: 2026-12-17
last-audited: 2026-12-18
audited-at: 327660196f5
doc-pr: 54974
implementation-prs: [54968]
tracking-issues: [54955]
supersedes: []
superseded-by: []
---

# RFC: Conductor off-host needs

Status: draft. Nothing is on main. The first implementation,
[#54968](https://github.com/kirodotdev/KiroCrew/pull/54968), ran the checks
inside the `kirocrew-core` tool server. Nine review rounds blocked it at one
point (§2.1), and it is now a draft. This revision moves every check to the
gateway. No code is written for it yet.

## 1. Summary

`resource_status` gains an optional `needs` list. Each need names one thing a
dispatch wave depends on beyond this host's memory, CPU and temp space:

| Need | What it answers |
|---|---|
| `disk:<path>` | free space on a work tree's filesystem |
| `pod:<name>` | the pod is up, down, or not this Crew's |
| `github` | GitHub API quota left |
| `ci:<owner>/<repo>` | queued and running CI runs, oldest wait |
| `aws` | the default AWS credentials are valid |
| `net:<host>` | the host answers on 443 |

The tool server does not run any check. It forwards the list, with the
gateway-signed caller token it already carries per call, to one gateway
route. The gateway attests the calling session, learns its agent, app,
sandbox tier and governance profile, and runs each check under them. Each
check is read-only, has a timeout, and answers one line.

The conductor's `host_health` rule gains one sentence: pass the wave's
off-host needs, and when one is short, unreadable or refused, dispatch the
lines that do not need it, hold the rest, and tell the owner.

## 2. Motivation

[rfc-host-memory-guard.md](rfc-host-memory-guard.md) gave the conductor a
host-health rule. Its §9 "Out of scope" list opens with:

> - CPU or load average, CI queue depth, network.

**This RFC changes that list.** It moves CI queue depth and network into
scope, together with GitHub API quota, AWS credentials, a pod's health and a
work tree's disk. The implementing pull request amends that §9 line. CPU and
load average stay out of scope.

The reason is the owner's request of 2026-12-17: resource monitoring should
be a core conductor rule, and the conductor should actively check the
resources available to the current task, network and AWS resources included.

Measured on one host on 2026-12-17: 100+ queued CI runs with the oldest
waiting 104 minutes, default AWS credentials answering
`InvalidClientTokenId`, and the work-tree disk at 94% used. A conductor saw
none of it before dispatching; each would surface as a failed or stuck worker.

The conductor could run `gh` / `aws` / `df` itself, but its `execute_bash` is
never auto-approved (`agent_materialization/conductor_agents.py`), so every
check would raise an approval prompt and an unattended patrol would stall on
it. `resource_status` is auto-approved (`agent_parts/spec_grants.py`).

### 2.1 Why not in the tool server

On pooled `kirocrew-core`, one tool-server process serves every dashboard
session. It runs outside the caller's sandbox, it cannot establish the
calling agent or owning app, and its governance ceiling is the one it started
with. So each check it ran was a read made on someone's behalf without
knowing whose rules apply. Review of #54968 cut the list need by need
(`net`, then `github`/`ci`/`aws`, then `pod`) and finally blocked `disk` too:
`validate_cwd` resolves a link before it checks containment, so an in-root
link to an automounted path outside the roots can trigger that mount before
the refusal. The gateway already holds the facts the tool server lacks.

## 3. Goals

- One call answers, per need: a reading, `short` (LOW, down, unreachable,
  invalid, over a bound), `unreadable (<why>)` when the check could not
  answer, or `refused (<why>)` when the argument or the caller's policy
  forbids the check.
- `unreadable` is unknown: neither enough nor short.
- A call without `needs` returns exactly what it returns today.
- No line, log or error carries a token, ARN, account id, credential source
  or role name.

## 4. Non-goals

- AWS service quotas, Kerberos tickets, model credit balance.
- Caching results between calls.
- Anything that changes state, signs in, mints or refreshes a token, or
  switches an AWS profile.
- Changing any other conductor rule; the round, replan and round-end
  sentences stay word for word.

## 5. Design

### 5.1 The product-shape decision

Every default conductor gets this sentence in `host_health`, after "you are
woken when the posture changes.":

> Pass it only the off-host needs this wave's lines have, from `disk:<path>`, `pod:<name>`, `github`, `ci:<owner>/<repo>`, `aws` and `net:<host>`. A need it reports short, unreadable or refused: dispatch the lines that do not need it, hold the rest, and tell the owner.

Holding is per line, not per wave. A `refused` need was never checked, so it
holds its lines like `unreadable` does. A wave of read-only lines passes no
needs. The rule names no recipe and no threshold; `host_health`'s "examples
only, not a rulebook" framing is kept.

### 5.2 Who the caller is

1. The tool server validates the arguments (§5.6), then sends
   `POST /api/session-needs` to its gateway with the caller token it got in
   this call's gateway-authored caller block. This is the same channel and
   the same headers `_resolve_tool_policy` (`mcp_shared_policy.py`) uses for
   `/api/session-tool-policy`.
2. The gateway verifies the token and resolves the session key, agent, owning
   app and project. A token it cannot verify, or a session key resolved only
   from the unsigned fallbacks (`identity_unattested`,
   `identity_unattestable`), refuses every need before any filesystem call,
   DNS lookup, subprocess or credential read.
3. The gateway reads the session's effective sandbox tier (the tier it
   launched that session under, after the organization floor) and its
   current governance ceiling, not a cached copy.
4. Every outbound check asks
   `governance_profiles.vet_and_audit("network.egress", host, session_key=…,
   agent=…, app=…, fail_closed=True)`, as
   `remote_session/git_gateway._egress_permitted` does. A deny is `refused
   (egress policy)`. The audit entry names the need kind, never its value
   when that is a path.

### 5.3 What each need reads

All reads are read-only. Each runs in the gateway with its own bound
(default 5 s, 15 s for the whole call).

| Need | Reads | Prints | standard | strict | cc |
|---|---|---|---|---|---|
| `disk` | `statvfs` on a path checked per §5.4 | free %, inodes, `LOW` | yes | path must be one the session's sandbox shows | same as strict |
| `pod` | this Crew's pod registry; the pod's health route on loopback | `up` / `down` / `not this Crew's` | yes | yes | yes |
| `github` | `GET /rate_limit` with the host's `gh` token | remaining / limit, reset time | yes | refused | refused |
| `ci` | Actions runs list, `status=queued` and `in_progress` | counts, oldest wait in minutes | yes | refused | refused |
| `aws` | STS `GetCallerIdentity`, default chain | `valid`, or `invalid (<error code>)` | yes | refused | only through `credential_process` in `~/.aws/config` |
| `net` | DNS, then TCP connect to 443 | `reachable (<ms>)` / `unreachable` | yes, after egress | after egress | after egress |

Rules for the table:

- Credentials are used, never read back. The `gh` token and AWS keys stay
  inside the client call. The answer never names the account, ARN, role,
  profile or credential source. An error prints its code
  (`InvalidClientTokenId`, HTTP 401) and nothing from the message body.
- A tier that hides a credential from the caller's own shell is refused for
  the need that would use it. The gateway must not hand a strict-tier session
  a check its sandbox exists to stop.
- `pod` reads metadata with no-follow (pinned) reads, answers only for pods
  this Crew started, and reports a provisioned but not yet started pod as
  `down` (as `pod status` does), not `not this Crew's`.
- `net` refuses IP literals and names that resolve to loopback, link-local
  (169.254.0.0/16, fe80::/10) or the cloud metadata address before
  connecting. DNS runs only after the egress decision permits the host.
- `ci` takes `<owner>/<repo>` matching GitHub's name rules and calls only
  `api.github.com`.

### 5.4 Path check that never leaves the roots

Span `40a9e621af97` on #54968: `validate_cwd` calls `realpath` and `isdir`
before it checks containment, so it can touch an automounted filesystem
outside `agent.subagent_cwd_allowed_roots` before refusing.

The gateway's disk check walks the path one component at a time, from the
matching root:

1. Lexical pre-check first: absolute, printable, no `..`, no UNC, lexically
   under a root. Else `refused`.
2. Open the root, then each component with `openat(dir_fd, name,
   O_PATH | O_NOFOLLOW)`. `lstat` a component before following it.
3. A symlink is read with `readlink` and resolved lexically. If the result is
   not under some root, refuse **before** opening its target. A link to
   another root is followed.
4. `fstatvfs` on the final descriptor. The path is never re-resolved, so a
   swap between checks cannot move it.
5. Windows: the same walk with reparse points screened before following.

Every refusal is the same one line, a missing path inside a root included,
so the answer reveals nothing about paths outside the roots. On strict and
cc the path must also be inside a directory the session's sandbox mounts.

`spawn_run`'s cwd guard keeps `validate_cwd` as it is. That guard has the
same resolve-before-contain order; moving it to this walk is another pull
request, outside this RFC.

### 5.5 A finished check takes no parked slot

Span `b9edb99c5d4d` on #54968: when every need is refused while still being
planned, the run is already settled, yet the handler returned a deferred step,
and with the parked-call table full (`DEFERRED_PARKED_MAX` = 64,
`mcp_shared_calls.py`) the caller got a retryable "Server busy" instead of
the answer.

- Validation refusals are answered in the same call, as text, before any
  gateway request.
- When the gateway's reply is complete on arrival, the handler returns text.
- Only a call still waiting on a check returns a deferred step.
- The parked-table check runs before any check starts, so a busy answer
  never leaves a started check behind.

### 5.6 Arguments

`needs` values are chosen by a model, perhaps from text it read. At most 16
items of at most 512 characters (one `FieldSpec` defines both, and the
advertised schema reads from it). Unknown kinds answer `not recognized` and
start nothing. A name longer than 20 characters, or one that looks like a
token, is echoed as `?`.

## 6. Migration plan

One pull request: the gateway route, the six checks, the tool-server
forwarding, the `host_health` sentence, and the amendment to
rfc-host-memory-guard.md §9. #54968 is rebuilt on it or closed.

### 6.1 How a non-author tests it on the real entry

The non-author check of #54968 stopped twice
(`reports/conductor-parallelism/unlock/preflight-check.md`):

- A standalone `kirocrew mcp-core` started by hand refuses `tools/call` with
  `identity_unattestable`. That gate is right and must not be bypassed.
- The tester's own session ran main's gateway, and as a `kirocrew-worker` it
  had no `pod_*` tools to start a pod running the PR head. A pod's Kiro
  sign-in is also the owner's step.

So the plan for the real entry:

1. The conductor's dispatcher starts the tester in a session that has Dev
   Fleet's `pod_up` / `pod_down` tools, with the worktree under
   `<repo>/.worktrees/<name>`.
2. The tester starts a pod on the PR head. The owner signs that pod in once,
   from its Dev Fleet row.
3. A session inside the pod calls `resource_status` with: no `needs`; one
   in-root `disk:` path; an in-root link to an out-of-root mount; each of the
   other five kinds; an unknown kind; 17 items.
4. Pass requires: the no-`needs` answer equals main's; one line per need
   within 15 s; the out-of-root link refused with no access to its target
   (audit hook or `strace -e trace=file`); no secret in any output or log;
   the same calls from a strict-tier session give the refusals in §5.3.

Exit criteria otherwise: a stalled check reads `unreadable`; a call whose
needs are all refused at validation answers with the parked table full; every
other conductor rule byte-identical.

## 7. Backward compatibility

Compatible: `needs` is optional, and the zero-argument call still validates.
Nothing is removed. A gateway older than the tool server answers the new
route with 404, and every need then reads `unreadable (gateway too old)`.

## 8. Alternatives considered

- Run the checks in the tool server (#54968). Blocked in review: it cannot
  know whose sandbox and egress rules apply (§2.1).
- A rule telling the conductor to run each check through `execute_bash`:
  +78 prompt words, an approval prompt per check under non-trusting approval
  modes, and output the model assembles itself. Rejected.
- Hold the whole wave when any need is short: wastes the lines that do not
  depend on it. Rejected.

## 9. Defaults taken

These were open in the previous revision. The conductor running this work
took a default for each. The plan, with these defaults, went to the owner on
2026-12-18; the owner chose no other path, and the conductor sent this
document for review on the recommended path. This is not an owner approval:
during review the owner may still narrow the scope to `disk` and `pod`, or
stop it.

- `unreadable` holds a line the same way `short` does: the lines that need
  it wait, the other lines go out, and the owner is told. Unknown is not
  enough.
- The per-tier column in §5.3 stands as written. On `cc`, `aws` runs only
  through a `credential_process` in `~/.aws/config`.
