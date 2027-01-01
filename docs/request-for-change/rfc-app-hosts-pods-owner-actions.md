---
title: Let apps run pods on hosts and ask the owner to act
summary: "Accepted 2026-12-22 by maintainer bolichen97 on [#57046](https://github.com/kirodotdev/KiroCrew/pull/57046). Nothing built; main checked at `f01e523336e`. Designs `ctx.hosts` (an app's hosts under the owner's grant and limits), pods on those hosts through a lane's run and forward transport, attaching a machine over the owner's ssh, owner actions asked in the chat with standing grants, and the sealed key and token hand-overs, across the eleven code pull requests [#57040](https://github.com/kirodotdev/KiroCrew/issues/57040) lists."
status: accepted
author: bolichen97
created: 2026-12-22
last-audited: 2026-12-22
audited-at: f01e523336e
doc-pr: 57046
implementation-prs: []
tracking-issues: [57040]
supersedes: []
superseded-by: []
---

# RFC: Let apps run pods on hosts and ask the owner to act

**Status:** `accepted` on 2026-12-22 by maintainer bolichen97 in [the sign-off](https://github.com/kirodotdev/KiroCrew/pull/57046#issuecomment-7945046591)
(an AI agent posted it from the maintainer's account on the maintainer's instruction; the
maintainer did not type it). Nothing is built; main was checked at `f01e523336e`. Read it
before the eleven code pull requests of section 8; [#57040](https://github.com/kirodotdev/KiroCrew/issues/57040) lists them all.

**Terms.** *Pod*: a Kiro Crew gateway of one checkout, started by `kirocrew pod up`
(`src/kiro_crew/pod/`). *Host*: a machine other than the gateway's own that runs pods.
*Lane*: a way to get a host, as a `RemoteProvisioner` (`platform/interfaces_runtime.py`).
*Owner*: the person whose computer runs the gateway. *Owner action*: an action only the
owner may take today, from the owner's own page. Pull requests are numbered 1 to 11 here;
App Kit levels are named, not numbered: each takes main's highest level plus one.

## 1. The problem

An app can run pods only on the gateway's own machine. `ctx.pods` (App Kit level 79,
`apps/pods_sdk.py`) acts on a pod of this computer, pinned to a checkout the app names.
Nothing lets an app start a pod on another machine.

An agent in a chat therefore cannot check a change on a real machine. The cloud launcher
can create a host, but its create and delete entry points refuse an agent caller
(`cloud/aws.assert_human_action`, called from `cloud/ec2.py`). A machine the owner
already has is reachable only by hand. The repository asks for a real-machine run on
every pull request that changes what runs (`docs/system-specs/common/testing-conventions.md`, "Real-machine
verification"), so today a person must do that part of the work.

Four smaller gaps sit on the same path:

- A pod copies this computer's kiro-cli sign-in store, and its refresh token, into its
  own home (`pod/runtime_home.py`).
- The owner's two dashboard token mints read the token from the Run Command output
  (`instances/token_mint.parse_token_from_stdout`), so it stays in the command history.
- A pinned app's update can add agent tools, which list under the auto-approved core
  MCP server. The pod CLI needs a systemd user manager, which many machines lack.

## 2. Goals and non-goals

Goals, each one a result a reviewer can check:

1. An app with the owner's grant launches and removes its own hosts in the owner's
   cloud account, inside limits the owner sets.
2. The app runs a pod of a commit of its checkout on such a host, reads its API and logs,
   and opens it in the owner's browser.
3. The owner can attach a machine they already have, over their own ssh, for one app.
   Detaching it never deletes or changes the machine, except for the app's own folder
   when the owner asks.
4. An agent tool can ask the owner, in the chat, for an owner action. The owner answers
   on a card, on a channel, or once for all later asks with a standing grant.
5. The owner chooses how pods sign in; no credential reaches an app, a log or an audit row.
6. Pods run on Linux without systemd.

Non-goals:

- An agent does not get the cloud launcher or the attach routes. It reaches hosts only
  through an app's tools, inside the app's grant.
- An app never attaches a machine on its own: only the owner's page, card, standing
  grant or approval mode does.
- Billing, quotas or a host lane other than the built-in EC2 lane and the attach lane.
  The lane seam stays open for a lane an edition adds.
- The Dev Fleet app's own pages and tools (they ship from the app's repository), and how
  a checkout declares its own pod build.

## 3. The design

The change adds three App Kit surfaces (`ctx.hosts`, `ctx.hosts.pod`,
`ctx.owner_actions`) and four fixes under them. Each part below names the pull request
that ships it (section 8) and its App Kit level by name.

### 3.1 How pods sign in (PR 1, PR 4; no level)

PR 1 stops the kiro-cli store copy. Every pod boot removes an old copy from the pod's
home. PR 4 adds `pods.sign_in` with three modes:

| Mode | What a pod gets |
|---|---|
| `host` (default) | No change: it borrows this computer's sign-in only while the `pod_host_sign_in` Feature Preview is on, and otherwise signs in by itself. |
| `api_key` | The key the owner saved for pods (`POD_KIRO_API_KEY` in this computer's `.env`), in the pod gateway's exec environment only. |
| `host_login` | Short-lived access tokens from this computer's Kiro Crew sign-in, over the host gateway's unix socket. Never the refresh token or a client secret. It needs `pods.host_login_allowed: true`, the owner's consent. |

If a mode cannot work, the pod starts signed out and records why (`sign_in_problem`). It
never falls back to another mode. `GET` and `POST /api/pods/sign-in` read and set the
mode. An app's own call cannot save a key, make the first `host_login` or withdraw
consent: only the owner can, on the page or through an owner action (3.6).

### 3.2 An app's hosts (PR 5, level `hosts`; PR 7, level `hosts.launch_sign_in`)

An app declares `"permissions": {"hosts": true}`, and the owner approves it at the trust
prompt. The gateway then gives the app `ctx.hosts`: `overview`, `providers`, `limits`,
`list`, `launch`, `status` and `remove`. Core's cloud launcher does the work, so the
app never holds the owner's AWS credentials.

- **Limits.** The owner's `app_hosts` config: live hosts per app (default 2), lifetime in
  hours (default 4), the allowed sizes. A host counts from its provision step until the
  lane confirms it gone. A launch that provably created nothing counts for nothing.
- **Removal.** `remove` asks the lane to delete the host and checks until it is gone. A
  failed removal keeps the host counted and states its cause. After 10 minutes the owner
  may forget the record, and the answer lists what to check in the cloud account. A
  lifetime sweep removes an expired host, even for a disabled app.
- **Errors.** Every text an app reads passes the app redaction and a mask for account
  ids, role session names and secret-key shapes.
- **Sign-in at launch (PR 7).** `launch(..., sign_in="api_key")` signs the new host in
  with no person in the loop. The host makes a one-time key pair. This computer seals its
  saved key to that public key and sends it over the launcher's own command channel.
  When pods use `api_key`, the pods' key travels in the same sealed payload.

### 3.3 Pods on those hosts (PR 2, PR 8; level `hosts.pod`)

`ctx.hosts.pod(job_id, verb, name, ...)` runs `up`, `status`, `restart`, `logs` and
`down` for a pod on one of the app's hosts. `pod_api` reads the pod: the pod always gets a
`GET`, and a `HEAD` drops the body. `pod_open` opens it for the owner's own dashboard request. One App Kit level carries
all of it, with `fetch_bases` on `up` and the lane rows, so no host has one part without
the others.

- **The transport.** A lane that carries pods declares `pod_transport` and hands out an
  object with two calls (`platform/interfaces_pods.py`). `run(script, timeout_secs)` runs
  core's fixed script, and `forward(remote_port, ...)` opens a local port to the host. The
  built-in EC2 lane implements both with Run Command and the Session Manager port forward.
  A script carries no secret; the one later exception is a sealed key (3.7). A lane
  with `run` only refuses the calls that need `forward`.
- **The code.** `up` sends a git bundle of the checkout's commit, or nothing when the
  host or the public upstream already has it. The upstream URL comes from the checkout's
  own git config, never from the app.
- **The host job.** A standard-library program that core sends with the script. It runs
  each pod job under systemd user units, or as a detached process where there is no
  systemd. It enforces a deadline per phase and reports `phase`, `error` and the log.
- **The token hand-over (PR 2, then PR 8).** No token is in a command's parameters or
  output. The gateway makes a one-time secret and sends only its SHA-256. A listener on
  the host's loopback answers only the connection that sends the secret, and the gateway
  takes the token over a short forward. PR 2 moves the owner's two existing mints to this
  hand-over (a host with no Python fails closed, `no_python`); PR 8 uses it for `pod_open`.

### 3.4 Hosts without systemd (PR 6, level `pods.cli`)

`KIROCREW_POD_BACKEND=auto` picks a detached backend on a Linux host not booted with
systemd. A detached pod is a process in its own session with a run record. It has no
memory, CPU, task or restart limits, and `pod status --json` says so
(`not_enforced`). There, an app's sandboxed backend cannot run the pod CLI's `status`,
`ls` or `down`. So `ctx.pods.cli()` runs a fixed set of pod CLI calls in the gateway,
outside the sandbox, with every credential dropped from the environment.

### 3.5 A machine the owner already has (PR 9, level `hosts.attach`)

Core adds an attach lane, `ssh_attach`, on every POSIX gateway. The owner attaches a
machine for one app from that app's page, or through an owner action (3.6). The routes
are under `/api/hosts/attached`, and only the owner's own dashboard session reaches them.

- **Consent.** The first attach answers `not_acknowledged` with the remote user and this
  sentence: "A pod on this machine runs as <user> and can read and change that user's
  files, and so can an agent that uses this host." The attach goes on only after the
  owner sees it.
- **Transport and confinement.** `ssh -T -o BatchMode=yes` with the owner's own ssh
  config and keys, strict host keys, and no agent or X forwarding. Everything the product writes on the machine stays in
  `~/kirocrew-host-pods/`. The job never runs `sudo`. The engine keys are dropped from
  every pod call.
- **Preflight.** A check reports what the machine lacks (git, Node.js, Python, a
  supported platform). `up` is refused until a check passes.
- **Detach.** Detach stops the pods and leaves the machine as it was. `clean: true` also
  deletes the folder. `ctx.hosts.remove` of an attached host detaches it and answers what
  stays on the machine (`left_behind`, `pods_stopped`, `pods_left`, `cleaned`).
- **The login PATH.** Many owners reach a machine through a ProxyCommand helper that is
  only on their login `PATH`. The attach lane's ssh children, and only those, get the
  owner's login `PATH` folders appended after the `PATH` they already get
  (`cloud/owner_login_path.py`). See open question 2.

### 3.6 Owner actions in the chat (PR 10, level `owner_actions`)

An agent tool returns `ctx.owner_actions.ask(kind, args)`. Core then asks the owner in
the calling chat, performs the action as the owner, and answers the tool with one state:
`done`, `asked`, `declined`, `owner_no_answer`, `owner_absent` or `refused`.

- **Core kinds.** `host.attach`, `host.detach`, `host.check`, `host.forget`,
  `host.sign_in_code` (with `renew: true` it starts a new code, as the page's restart
  does), `host.attached_for_others` (the hosts this app's tools attached for another app),
  `pod_sign_in.set_mode`, `pod_sign_in.set_key`, `pod_sign_in.remove_key`,
  `gateway.restart` and `gateway.cutover`. A kind refuses an argument it does not take
  with `invalid_argument`.
- **App kinds.** An app declares its own in its `ownerActions` manifest block (a fixed
  verb, a risk, a route). Core writes the card's sentence, never the app.
- **Surfaces.** A card in the dashboard chat (only core raises it), a Telegram or Discord
  question, or a standing grant: scoped (a destination glob), listed and revocable on the
  app's page, made only by the owner's press on a card.
- **Approval modes.** Owner actions follow the standing rule (`AGENTS.md`, "YOLO and
  Trust stay unbound") with no new decision: the decider is the one that answers a
  deny-rule override card, so it answers wherever that card is answered. A live YOLO
  answers every kind, a sub-agent's call and the chat's own background turns included.
  "Trust all tools" answers them on the owner's own turn (in a session, also an admitted
  teammate's turn), for the agent's own call. Normal, Reads and "Approve for me" answer
  nothing, nor does any mode on a Bot's channel-server turn. A channel conversation gets
  the channel's question. The held set and the irreversible cloud command rows name shell
  commands, which no owner action runs; `host.forget` deletes a record, not a resource.
- **Not approvals.** The owner types the pods' key into a field on the card, and the
  model never sees it. An ask whose arguments carry a secret-named key is refused.
  Creating a standing grant stays the owner's click. No mode answers either.
- **Risk classes.** The install card and the app's page show each kind as `low`, `high`,
  `owner_types` (the owner types the value) or `no_question` (`host.check`,
  `host.sign_in_code`, `host.attached_for_others`: nobody is asked). The classes are
  disclosure only and change who answers nothing.

### 3.7 The sealed key on an attached host (PR 11; no level)

While pods sign in with `api_key`, an `up` on an attached host waits a bounded time for
the pods' key. The host job makes a one-time key pair with the pod driver's Python. The
gateway seals the pods' key alone to that pair, that run and that pod, and sends it on
the job's standard input. The key is written only in the confined folder at mode 0600.
The attach sentence then adds "and receives the pods' Kiro API key". A host attached
before needs the owner to acknowledge again. The hosts never block a mode change that
leaves no key to send. A reachable host deletes the key at once. Core marks an
unreachable host `key_remove_pending`, and the host deletes the key first on its next
contact. Every detach deletes it.

### 3.8 New and changed agent tools wait (PR 3; no level)

An app adopted from a pinned repository lists, with no approval, only the tools whose
declarations equal the frozen block. A new tool, or a changed one, waits for the owner's
approval of its exact declaration (`<name>@<sha256>`). When an update adds the `hosts`
grant and new tools, both wait behind one card.

## 4. What does not change

`ctx.pods` on this computer, the owner's launch wizard, `cloud/aws.assert_human_action`
(best-effort friction, as its docstring says), the sandbox scope, the deny rules,
governance, the approval-mode decisions, and `host` as a pod's default all stay as they are.

## 5. Alternatives not taken

| Alternative | Why not |
|---|---|
| Do nothing | A person keeps doing every real-machine run by hand. |
| Let an agent call the cloud launcher | No per-app limit, no grant the owner approved, and spending in the owner's account with no app named. |
| The app runs `aws` and `ssh` itself | The owner's cloud credentials and ssh keys reach app code. The app backend is sandboxed, with no audit of what it touched. |
| Put the Dev Fleet app's code in core | The no-built-in-apps rule. Every part here is an app-agnostic seam. |
| Return the token in Run Command output (main today) | It stays in the command history. |
| Lend pods the refresh token | A pod that leaks it signs in as the owner until revoked. Short-lived access tokens expire. |
| One pull request, or stacked drafts | About 300 files in one review; a stacked draft gets no CI and fails the single-commit guard. |
| Prepend the login `PATH`, or widen it for every child | Prepending changes which program a name runs today. Widening reaches children that need nothing new. |
| Attached host key: the gateway runs the host's own `kirocrew` | A host without `kirocrew`, which is the common case before the first `up`, gets no key. |
| Refuse a mode change while an attached host holds the key | A dead machine would block the owner's own setting. |
| Owner actions only on the app's page | An agent in a chat could not finish the task, and the owner would have to leave the chat to click. |

## 6. Security and privacy

Every credential and where it lives:

| Credential | Where it lives | Who never sees it |
|---|---|---|
| The engine's Kiro API key | saved on this computer; on a launched host only after PR 7, sealed | apps, agents, logs, audit rows |
| The pods' Kiro API key | this computer's `.env`; a pod's exec environment; a launched host's sealed payload; an attached host's confined folder at 0600 (PR 11) | apps; agents, except one that uses an attached host (residual risks below); there, any process not running as the remote user |
| The owner's Kiro Crew sign-in | this computer; a pod gets access tokens only, over a unix socket, while an app holds the lend grant | pods (no refresh token), apps |
| The owner's cloud profile | this computer; an app names it, core uses it | apps (errors are masked) |
| The owner's ssh keys and config | this computer; used by core's ssh only, with no agent forwarding | the host, apps |
| A pod's dashboard token | made on the host, taken over a short forward by a one-time secret whose digest alone travels | command history, apps (`pod_api` spends it in the gateway) |

What each actor can and cannot do:

- **An app** launches, lists and removes only its own hosts, inside the owner's limits.
  It runs pods only there and only reads a pod. Core refuses the pod's credential routes
  and its owner-only reads (`is_credential_route`, `is_owner_only_read`), as for `ctx.pods`. An app cannot save a key, start the first `host_login`,
  attach a machine, forget a record or answer its own owner action.
- **An agent** uses an app's tools. A new or changed tool waits for the owner. It can ask
  for an owner action but cannot be the owner's yes, and it cannot make a standing grant.
- **A launched host** gets the commit, core's fixed scripts and, with `api_key`, the
  sealed keys. **An attached host** runs pods as the remote user, inside the confined
  folder, with no `sudo`. The attach sentence says exactly that before the owner agrees.
- **A sub-agent** acts only through the same tools. For its owner actions only a
  standing grant or a live YOLO in its parent chat answers.

Audit: every call writes one row, and no row carries a key, a token or a profile.

Residual risks: an agent that uses an attached host, and any process running as the
remote user, can read that user's files and the pods' key, which the owner accepts with
the attach sentence; a detached pod has no resource
limits (`not_enforced`). The `page_app` field on attach is an in-page guardrail, not a
boundary between apps, so `host.attached_for_others` lists only the hosts core recorded
as asked by the calling app's own tool (`asked_by`), never a page's claim.

## 7. Backwards compatibility

- PR 1 removes the staged kiro-cli store from pod homes. A pod that relied on it signs in
  by itself or through a mode in 3.1.
- PR 2 is breaking for a host with no Python: the token mint fails closed with
  `no_python` instead of reading the token from the output.
- PR 3: tools of a pinned app that listed before now wait if their declaration changed.
- Every new App Kit surface is guarded on `ctx.sdk_level`. An older gateway refuses a
  newer keyword with `TypeError`, and an older app sees nothing new.

## 8. Rollout

Each pull request is one commit into `main`, opened when what it needs has merged.

| Wave | PR | Title | Level |
|---|---|---|---|
| 1 | 0 | `docs(rfc): let apps run pods on hosts and ask the owner to act` (this one) | none |
| 1 | 1 | `fix(pod): stop copying the host's kiro-cli sign-in into every pod` | none |
| 1 | 2 | `fix(cloud): hand the dashboard token over without command history` | none |
| 1 | 3 | `feat(apps): hold a pinned app's new or changed agent tools for approval` | none |
| 1 | 4 | `feat(pod): let the owner choose how pods sign in` | none |
| 1 | 5 | `feat(app-sdk): let an app launch and remove its own hosts via ctx.hosts` | `hosts` |
| 2 | 6 | `feat(pod): run pods as detached processes on linux without systemd` (needs 4) | `pods.cli` |
| 2 | 7 | `feat(cloud): sign a new host in with this computer's saved kiro api key` (needs 4, 5) | `hosts.launch_sign_in` |
| 2 | 8 | `feat(app-sdk): let an app run pods on its hosts via ctx.hosts.pod` (needs 2, 5) | `hosts.pod` |
| 3 | 9 | `feat(app-sdk): attach a machine the owner already has for an app's pods` (needs 8) | `hosts.attach` |
| 4 | 10 | `feat(app-sdk): let an app tool ask the owner for an owner action` (needs 7, 9) | `owner_actions` |
| 5 | 11 | `feat(app-sdk): give pods on an attached host the pods' key` (needs 10) | none |

The serial path is 5, 8, 9, 10, 11. Each pull request rebases onto the newest `main`,
regenerates the baselines it moves and takes its level number right before it merges.
Each code pull request runs Before on `main` and After on its own head on a real machine,
then deletes it; 8 to 11 also run on a machine attached over ssh and in a container whose
PID 1 is not systemd.
The Dev Fleet app adopts all of it, at the final level numbers, after a core release.

## 9. Questions for maintainers (answered in the sign-off)

Owner actions are not a question: they follow the standing rule and the decisions
[2026-12-08](../decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md),
[2026-12-12](../decisions/2026-12-12-yolo-also-answers-the-held-override-rules.md) and
[2026-12-13](../decisions/2026-12-13-a-deny-rule-refusal-follows-the-mode-of-the-chat-it-came-from.md),
[2026-12-18](../decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md) and
[2026-12-22](../decisions/2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md)
through the same decider (3.6), and PR 10 adds no decision entry.

1. **The kill-ratchet exception (PR 8).** `cloud/host_pod_job.py` adds one entry to
   `BYPASS_SITES` in `test/test_kill_chokepoint_ratchet.py`. It is a standard-library
   program that runs on the host and that the gateway never imports. Its one group
   signal stops a detached job it started itself in a session of its own, the same
   ground as the entries already there. Do you accept the entry?
2. **The appended login `PATH` (PR 9).** The attach lane's ssh children get the owner's
   login `PATH` folders appended after the `PATH` every ssh child already gets. A name
   that resolves today still runs the same program, and only a name that resolves nowhere
   today can now be found, in one of the owner's own folders. No other child process of
   the gateway gets those folders, and the login shell runs once, with no terminal and a
   10 second limit. Do you accept this?
3. **Detached pods without limits (PR 6).** A detached pod enforces no memory, CPU, task
   or restart limit and reports `not_enforced`. Do you accept that for hosts without
   systemd?
