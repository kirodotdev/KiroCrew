---
title: Shared runners -- run a chat's agent on compute an organization shares, through a server it hosts itself
summary: "Nothing on main; it changes no code. Proposes runners: machines, containers or cloud sandboxes an organization shares through a Kiro Crew Server it hosts itself, so a chat's agent keeps running with the person's computer off; asks for an exception to the rule that a session environment is a disposable worker. Verified at `46308db5ff`."
status: draft
author: trev-null
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 46308db5ff
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Shared runners

> **Status:** `draft`. Acceptance requested from a maintainer. Nothing here is on main.
> This document describes the proposal. Most of the design has also been built and run
> on a fork, and §9 says what that showed, what has run only against stand-ins, and what
> is not built. Statements about what Kiro Crew does today were read at `46308db5ff`.
>
> The design was written up after it was built. Accepting this document does not accept
> that code as it stands: §11 splits it into phases that are each reviewed, changed or
> dropped on their own.

## 1. Summary

Session Environments runs a session's workspace tools on a remote machine, but the agent
stays on the gateway, so a turn stops when that gateway does. A remote crew keeps
working with the laptop closed, but it is a separate Crew with its own owner, memory and
settings. Neither lets several people's Crews share machines, queues work between those
people, or shows an administrator what runs where.

This RFC adds **runners**: machines, containers or cloud sandboxes that an organization
shares through a **Kiro Crew Server** (a new deployment someone can host). The server
lends a runner to a person as a **lease**, under limits and an audit log that cover
everyone. In a person's Kiro Crew the server is one more Session Environments provider,
except that the chat's agent runs on the runner and keeps working while their computer
is off.

The existing providers do not change. Each person's Crew and memory stay on their own
computer, and the server hosts no Crew and runs no agent.

### 1.1 Decisions

1. The agent runs on the runner, not only its tools. Session Environments keeps it on
   the gateway deliberately, so this is an exception to a recorded decision (§5.1).
2. A small self-hosted server decides who may use what. It hosts no Crew and runs no
   agent (§5.2).
3. Everything a runner does belongs to a lease, which has one owner, a hold and a
   defined end (§5.4).
4. People share their own agent sign-ins with the server, sealed, so their chats run on
   their own accounts (§5.7).
5. A pool may start its runners as cloud sandboxes. The server then holds that one
   provider key (§5.9).
6. A connected computer runs its own person's leases by default (§5.10).
7. People can share a folder or a chat that lives on a runner (§5.11).

## 2. Motivation

### 2.1 Current state (verified at `46308db5ff`)

**Session Environments** (`docs/system-specs/modules/providers.md`, a developer feature
preview) offers four kinds of remote machine:

| Provider | What a session gets | Reached with |
| --- | --- | --- |
| Coder | A workspace from a named profile, on a Coder deployment | The gateway's own `coder` login |
| Fly.io Sprites | One persistent VM per session, which goes cold when idle | A Sprites token in the gateway's vault |
| boxd | One persistent VM per session, which hibernates when idle | The gateway's own `boxd` login |
| Connected computer | A folder on one computer the person enrolled | That computer's link to this gateway |

- **The files outlive the laptop.** A Coder workspace, sprite or boxd machine keeps its
  disk while the gateway is off, and an archived session's machine is kept for 7 days
  (`ARCHIVED_RETENTION_DAYS`).
- **The agent does not.** "The conversation, memory, lessons, skills, approvals, tool
  gate, audit log and engine stay on the gateway; the guest holds only the workspace, a
  tool server for it and no model credential" (`providers.md`, "Placement and the tool
  fence"). After a disconnect the turn in progress is lost until the person presses
  Resume.
- **Each gateway provisions for itself.** One Coder deployment can serve many people and
  apply its own quotas. Kiro Crew adds nothing on top: each session gets a workspace or
  VM of its own, and no gateway knows what another has running.
- **The tool fence needs KAS.** Only KAS takes its tool allowlist over the wire, so
  `check_remote_workspace_supported` refuses every other backend.

**A connected computer** is behind a preview of its own, off by default, and Linux only.
It dials out to the gateway, which is usually a remote crew.

**Kiro Cloud Sessions** ran a whole chat, agent included, in a Kiro cloud sandbox. It
was the one session environment that did, and it has been removed (`providers.md`, "Kiro
Cloud Sessions (removed)").

**Remote crews** (`instances.md`) do keep agents running with the laptop closed, because
the whole gateway is on the other machine. That machine can be one the person reaches
over SSH, an EC2 instance that `kirocrew cloud launch` creates, a Fargate task, a Lambda
MicroVM or, behind a preview, a Kiro managed environment. Switching to a remote crew
gives that machine's agents, memory and settings. It is a second Crew, with its own
owner.

**Shared Crew** (`shared-crew.md`) lets several people into one Crew. Every turn runs on
the host that owns it. [rfc-per-person-execution](rfc-per-person-execution.md) changes
whose account a turn runs as, not which machine it runs on.

### 2.2 Problems

| Gap | Where it breaks |
| --- | --- |
| A turn ends with its gateway | A long task on a Sprite stops when the laptop sleeps, although the sprite is still there. Avoiding it means moving the whole Crew to an always-on machine. |
| A Crew cannot scale beyond its machine | Every agent in a Crew runs on the machine its gateway is on, so that machine's memory and CPU limit how many can work at once. Session Environments moves the tools and builds elsewhere, but not the agents. More room means a bigger machine, or connecting another whole Crew. |
| Existing machines cannot be lent out | The VM providers create a machine per session, Coder creates a workspace per session, and a connected computer serves the gateway it is enrolled with. A team with a few large machines, a Mac or a scaling group has no provider that lends slots on them to everyone's gateways. |
| No limits or record across people | Each gateway sees only its own sessions, and a provider's quota knows nothing about chats. Nothing in Kiro Crew queues work fairly between people, caps what one person may hold, or shows what runs where. |
| One environment per chat | A Linux chat cannot run one macOS build elsewhere and carry on. With remote dispatch turned on it can open a session on a connected crew, which is another whole Crew with its own files. |
| A prepared workspace cannot be copied | A boxd profile can start from a saved snapshot and Coder has templates, but both are prepared in advance. A chat cannot open several sessions in copies of its own workspace as it is now. |
| Remote work cannot be handed over with its files | *Send a copy to* and export move a conversation to another Crew, without its project files. People can work on the same files only inside one Shared Crew. |

### 2.3 What makes this hard

Five problems shaped the design, and most of the security review will be about them.
Each entry states the problem, the decision and what the decision does not solve.

#### Harness credentials

A runner has no model account. One shared organization key would lose per-person limits,
billing and attribution. Copying a person's login folder does not work either, because
some harnesses keep a login that refreshes itself on one machine and cannot be carried
to another.

**Decision.** Each person shares their own sign-ins once, from the computer that already
has them. The server keeps them sealed. For Claude Code, Kiro and DeepSeek the agent
never holds the sign-in: its model requests go through the server, which adds it. Every
turn runs on its sender's account (§5.7).

**Note:** this does expose the harness's exchanged credentials to the operator of the
server.

#### Secrets, and keeping a person's identity

A chat also needs a private repository or a cloud account. A commit or deployment made
on a shared runner must be recorded as that person's, not the runner's. The person must
also resolve to the same member after a renamed email, a reconnect, a new runner or a
resumed cloud sandbox.

**Decision.**

- A member is keyed by identity provider, issuer and subject. An email is never the key
  (§5.2).
- A runner has an identity of its own and never holds a member token, so holding a
  runner never means acting as a person.
- Members store their own secrets. A GitHub secret carries the commit name and email
  with the token. Secrets are mounted outside the workspace, and only on leases that
  person alone can use (§5.7).
- Connectors and other signed-in accounts stay on the person's computer. A tool call
  that needs one travels back to it (§5.6).
- A resumed cloud sandbox gets what the server holds at that moment, so a deleted secret
  does not come back. A copied sandbox is stripped of its source's identity before it
  gets its own (§5.9).
- Disabling a member stops their agents and closes their connections at once. Their
  files are kept for the usual hold. Their sealed sign-ins and secrets are deleted after
  7 days, so that a mistake can be undone.

#### Security between people on one runner

A runner serves people who should not see each other's code. Their agents run arbitrary
commands side by side, or one after another on the same disk.

**Decision.** Each lease runs in its own container, with only that lease's folder
mounted. A runner without a container engine serves one lease at a time unless its
operator says otherwise. A lease's own secret is needed to run anything in it, and its
files, containers and secrets are removed when it ends. A scaled pool can also discard
the machine after each lease (§5.4, §5.5).

**Not solved.** How well people are separated depends on what the runner is:

- **Containers on a shared machine.** This is the weakest case. Containers share the
  machine's kernel, so an agent that escapes its container can reach other people's
  leases. Leases also have no CPU, memory, disk or network limits, so one can slow the
  others. A pool that needs more should run one lease per machine, or use cloud
  sandboxes.
- **Cloud sandboxes.** Each lease has a sandbox of its own, so the separation is the
  provider's. On E2B and SPACE each sandbox is a Firecracker virtual machine. A service
  that uses containers instead would give less.
- **A person's own computer.** It runs only that person's leases, so there is nobody
  else to reach. The risk is to the computer itself. Kiro Crew's own agent sandbox
  protects it, at the level the person set. Windows has no such sandbox (§5.10).

#### How long a session's data is kept

If files are deleted early, a person returns to find the work gone. If they are kept too
long, idle work fills machines, costs money and leaves code at rest. One timer cannot
serve both cases, because a runner slot is expensive and a stopped disk is cheap.

**Decision.** Three stages: release the slot when idle, keep the files for a while, then
delete them. Administrators set each limit. A person can shorten the first and ask for a
longer second, up to the pool's limit.

What is possible depends on what the runner is:

| Runner | Can idle work be paused? | Can files outlive the hold? |
| --- | --- | --- |
| Container on a shared machine | No. A held chat keeps its slot on the machine | Only as a snapshot on the server, off by default |
| Cloud sandbox | Yes, where the provider can pause and resume a sandbox, as E2B and SPACE do. Its files and conversation stay in it and its slot is freed | Yes: first in the paused sandbox, then as a snapshot. Both are on by default |
| A person's own computer | No. A held chat keeps its slot | Only as a snapshot on the server, off by default. If the computer is off for more than 10 minutes, its chats end there and their files are removed when it returns |

The defaults for each kind of data:

| Data | Where | Kept by default |
| --- | --- | --- |
| A running agent and its files | Runner | While work runs, then 30 idle minutes |
| Files of a held lease | Runner | 60 more minutes; a person may ask for up to 8 hours |
| Files after the hold, runner pool | Server, encrypted snapshot | **Deleted.** 14 days if the administrator turns snapshots on |
| Files after the hold, cloud sandbox pool | Paused sandbox, then an encrypted snapshot on the server | 3 days paused, for at most 3 chats per person per pool, then 14 days as a snapshot |
| Conversation of a private runner chat | Lease folder, and the person's computer once it has received it | As the files above; on the computer, as any chat |
| Shared conversation | Server | The newest 2,000 entries, until sharing stops. No time limit |
| Commands an agent ran on a borrowed runner | Server: each command and the last 64 KiB of its output | The newest 50 for each lease, until 7 days after the lease ends |
| Sign-ins and secrets | Server, sealed | Until the person deletes them, or 7 days after they are disabled |
| Audit | Server | 400 days |

#### Sharing sessions

When several people drive one agent, the design has to say whose account pays, whose
permissions apply, who sees each reply, and what happens to someone removed during a
turn.

**Decision.** There is one conversation. Each turn runs on its sender's sign-in, puts
its approval requests to that sender, and reaches tools on that sender's computer.
Access is checked on every frame. Sharing a local chat leaves it running where it is and
posts its prompts and replies to the server (§5.11).

## 3. Goals

1. A chat's agent runs on a runner, with any harness the runner carries, and keeps
   running while the person's computer is offline.
2. A chat keeps its files across its messages. An idle chat gives its runner back within
   limits an administrator sets.
3. Administrators share compute by group. People pick by what they need: an OS, an
   architecture, or anything free.
4. An agent can borrow a runner for one step, and a chat can open sessions in copies of
   its cloud sandbox.
5. One person's lease never reaches another person's files, sign-ins or secrets, except
   in a folder they chose to share (§2.3).
6. Runners and gateways only dial out. No inbound port opens on either.
7. The server has no model credential of its own.
8. A gateway that connects no server runs none of the client, and its commands, settings
   and providers keep their meaning. §7 lists the small changes it does get.

## 4. Non-goals

- **Replacing an existing provider.** Coder, Sprites, boxd and connected computers,
  remote crews and Shared Crew all stay as they are.
- Hosting a Crew, a dashboard or a person's memory on the server.
- Moving a running agent, or its files, from one runner to another.
- A general cloud provisioner. Outside cloud sandbox pools, the organization deploys its
  own runners.
- Billing.

## 5. Design

### 5.0 Terms

| Term | Meaning |
| --- | --- |
| Server | Kiro Crew Server: one process with one SQLite database. |
| Member | A person the server knows, keyed by identity provider, issuer and subject. |
| Client | A person's own gateway, connected to a server with a member token. |
| Runner | A machine, container or cloud sandbox that runs the runner program and takes leases. |
| Runner pool | Runners that share settings: isolation, holds, limits, scaling, cleanup. |
| Compute group | What an administrator shares with people: a name over one or more pools. |
| Lease | One slot on one runner, for one owner. |
| Session host | The runner's process that starts a chat's harness and relays it to clients. |

"Runner pool" is written in full where it could be confused with the warm session pool
([rfc-adaptive-warm-pool](rfc-adaptive-warm-pool.md)).

```text
 person's gateway                 server                        runner
 (client)                  (control plane only)
 chat ── pipe ── relay ──wss──> session channel <──wss── session host ── harness
                               members, groups,                 │
                               pools, leases, audit      lease folder + container
```

### 5.1 The agent runs on the runner

**A chat's agent runs on the runner, beside its files, and not on the person's
gateway.** That is what keeps a chat working while the person's computer is off. It also
lets a team add machines when it needs more room, instead of each person needing a
bigger one.

This is an exception to a recorded decision. Session Environments keeps the agent on the
gateway on purpose. `providers.md` calls a session environment "a disposable worker,
never a second crew", and says that running the engine there would put "memory and
approvals out of the gateway's reach". That stays right for the existing providers,
which do not change. It cannot meet goal 1, because an agent on a sleeping gateway does
not run.

We compared three places to run the agent, and prototyped the first and third as well
(§10):

|  | On the gateway, as today | On the runner (chosen) | On the server, with the person's whole Crew |
| --- | --- | --- | --- |
| Keeps working when the person's computer is off | No | Yes | Yes |
| People with their own Crews can share machines | No | Yes | Yes |
| Crew and memory stay on the person's computer | Yes | Yes | No |
| Model sign-in stays on the person's computer | Yes | No | No |
| Harnesses | Kiro Agent only | Any the runner has | Any |
| New things to run | None | One server | A server, a relay, wildcard DNS and one always-on sandbox per Crew |

Running the agent on the runner gives up three things the gateway provides today. Each
has a replacement:

| What the gateway did | What does it on a runner |
| --- | --- |
| Kept the model sign-in | The server keeps it sealed. For Claude Code, Kiro and DeepSeek it never reaches the agent (§5.7) |
| Limited which tools the agent could use | The lease limits what the agent can reach (§5.5) |
| Handled the agent's permission requests | The person's chat still does while it is connected. A small gateway in the lease can answer when it is not (§5.6) |

### 5.2 Kiro Crew Server

The server signs people in, keeps pools, leases and shares, and passes frames between
two WebSockets. It runs no agent and hosts no Crew.

- **Sign-in.** People sign in through the organization's identity provider, with OpenID
  Connect or SAML 2.0, or with an account kept on the server. An email counts only when
  the provider has verified it, so nobody can claim a colleague's address first. Groups
  come from the provider, and administrators can also keep their own. Groups with the
  same name from two providers stay separate.
- **First start.** A one-time setup code creates the first administrator.
- **Connecting a Kiro Crew.** The person approves the connection on the server's page.
  Their gateway then holds a token in its vault, never in `config.json`. A gateway on
  another machine uses a pasted one-time code.
- **Administration.** A web portal and a JSON API.

### 5.3 Runners, pools and groups

- **Joining.** A runner registers with a one-time token, or with a pool's reusable token
  that expires. It connects out to the server and asks for work. Its own token changes
  every 24 hours, and an administrator can revoke it at once. Work waiting in the queue
  never carries a secret.
- **Facts about a runner.** A runner reports its OS, architecture, CPUs, memory and
  GPUs, and the server uses them to place work. An administrator can add labels but
  cannot change those facts by hand, so a mislabelled Linux machine never gets macOS
  work. The facts are the runner's own claim. They decide where work fits, never who may
  use a runner.
- **Pools.** A pool is a set of runners that share settings: how leases are isolated,
  how full a runner gets, how long idle work is held, what one person may use, and how
  the pool scales and cleans up.
- **Compute groups.** A group is what people pick. It names one or more pools and who
  may use them. It can be split by kind, so one group offers *Any OS*, *Linux* and
  *macOS*. *Any OS* goes to the kind with the most free slots, which keeps a single Mac
  free for work that needs one. People never pick a pool, but a chat shows the pool and
  runner it is on.

### 5.4 Leases

Every use of a runner is a lease. One kind of lease holds a chat or a shared folder. The
other is a runner an agent borrows for one step (§5.8).

```text
 waiting ─> starting ─> active <─> held ─┬─> ended
    ^           ^                        └─> saving ─> parked
    │           └── same cloud sandbox ─────────────────┤
    └────────────── from a snapshot ────────────────────┘
 (any live state can end as failed, with a reason)
```

| State | Behaviour |
| --- | --- |
| Waiting | First come, first served among leases that compete for the same pools. A lease that cannot use what is free (another OS, a personal limit) does not block one that can. A lease no runner could ever meet is refused with the missing requirement, not queued. |
| Held | Keeps the slot and the files. The chat's next message resumes it on the same runner. |
| Parked | Gives the slot back and keeps the files, in a snapshot or a suspended cloud sandbox (§5.9). |
| Failed | A runner silent for 90 seconds gets no new leases. After 10 minutes its leases fail, or go back to their last snapshot if they have one. Time the server itself was down counts against nobody's hold or runner. |

The idle time is the shortest of the pool's, the group's and the person's own choice.

**A lease has a secret.** The server gives it once, to the gateway that asked. A
command, file or session on that lease needs it beside the member token, so a stolen
member token alone does not open running workspaces. A shared folder's lease has no
secret and follows the folder's shares instead.

**Clean-up.** When a lease ends for good, the runner removes its folder, secrets,
containers and their anonymous volumes. In a scaled pool the runner is also retired, so
the next lease gets a fresh machine. A runner that returns after its lease failed is
told which folders are stale and clears them.

**Snapshots.** The runner packs and encrypts the folder with a key the server minted and
sealed, then uploads the result. Snapshots are files under the server's own home. The
server holds both the sealed key and the ciphertext, so this protects against a copied
file or backup, not against the server's operator.

### 5.5 Isolation between leases

A lease normally runs in a container of its own. An operator can allow two other kinds:

| What a lease runs in | How it is confined | Allowed when |
| --- | --- | --- |
| A container | It sees only its lease's folder and the chat's secrets, which are read-only. All capabilities are dropped and it can gain no new privileges | The runner has a container engine |
| A container that can run containers | For work such as image builds. It uses Sysbox, rootless Podman or, if the operator names it, privileged mode. It is weaker (below) | The operator offers it |
| No container | It runs as the runner's own user, with a cleaned environment | The runner serves one lease and then exits, is the person's own desktop, or the operator accepts the risk |

**Known limitations.**

- Containers use the engine's default network. Egress and the cloud metadata address are
  the operator's to block, and the documentation has to say how.
- Lease containers get no CPU, memory or disk limit. Slots are a count, so one heavy
  lease can slow its neighbours.
- A container that can run containers keeps its capabilities and may gain new
  privileges. Sysbox maps root to an unprivileged host user. Rootless Podman turns off
  seccomp, AppArmor and the masking of `/proc`. Privileged mode separates nothing from
  the host.
- A runner that is itself a container runs privileged to nest an engine, or uses the
  host's engine socket. Either makes the runner host itself trusted.

### 5.6 A chat on a runner

The person's gateway takes a lease and connects to it through the server, in the place
where it would start a local agent. A process on the runner, the **session host**,
starts the real agent in the lease and passes its messages back and forth.

- **Disconnects.** The session host numbers what the harness says and keeps it in the
  lease folder. A gateway that comes back asks for everything after the last number it
  saw. The harness is not restarted.
- **Tools.** Kiro Crew's own tools (sessions, the board, memory, artifacts) must also
  work with the computer off. So the session host starts one headless gateway inside the
  lease, with a new, empty data home there. The person's connectors, computer use and
  Bots stay on their computer. Calls to them travel over the same channel and fail with
  a clear error when that computer is off.
- **Memory.** The lease's gateway starts empty, so the memory tools act on the lease's
  own memory. A message sent from the person's computer is still built there, so
  whatever their Crew adds to a prompt goes to the runner with it.
- **Approvals.** A chat follows the same approval rules on a runner as on the person's
  computer. Its Trust and YOLO carry over, whether YOLO is set for the chat or for the
  whole gateway. As everywhere in Kiro Crew, Trust asks once a session for the calls it
  still asks about, and YOLO asks only for the class held for a person. The sessions and
  sub-agents the chat starts in the lease follow it. In a shared folder, each turn
  follows its sender's settings. Neither mode widens what the lease can reach (§5.5), and
  a policy file that forbids one still does.
- **With the computer off.** Trust carries on. A YOLO with an end time still ends on time,
  because the runner keeps its own clock. One without an end time goes on until the
  computer is back. While the computer is connected, turning either off reaches the
  runner at once.
- **Who applies them.** The harness's permission requests go to the person's chat while
  it is connected. Otherwise the lease's gateway decides, under the same mode and the
  person's own security and admission policies, denied commands and profiles, copied in
  when it starts. It does not start if one of them cannot be read. A request that still
  needs the person waits until they return. A shared folder's lease has no gateway
  (§5.11), so there only the sender's computer decides, and a request waits while it is
  off (question 9).
- **Sandbox.** The lease's gateway runs commands without a sandbox of its own, because
  the lease is its boundary and a container has no nested sandbox. A policy that
  requires a sandbox still refuses.
- **Sessions and sub-agents** that the chat starts run in the same lease and share its
  memory. A sub-agent that could never fit there is refused at once (*Small runners*,
  below).
- **Switching.** A chat already on a runner can pick another, which applies to its next
  message. The conversation moves and the files do not. A chat that started on the
  person's computer stays there, because every session environment is fixed once a chat
  has started.

#### Small runners

Kiro Crew normally runs on a workstation or a server with room for several agents. A
runner can be much smaller, because an organization may size a cloud sandbox or a
container for one chat. A chat's sub-agents run in its lease and share that memory.

By default a sub-agent starts only when about 3 GB is free: 2 GB that must stay free, and
about 1 GB for the sub-agent. Otherwise it waits in a queue. That works on a larger
machine, where other agents finish and free their memory. On a runner with less than that
in total, no wait can help. The sub-agent would sit in the queue for 30 minutes, the
default limit, and then fail, while its chat waits for an answer that cannot come.

So a lease's gateway refuses such a sub-agent at once and says why. The chat's agent can
then do the work itself, or open a session in a copy of its cloud sandbox, which has
memory of its own (§5.9). Every other gateway keeps the queue as it is today.

- **Only what can never fit is refused.** The test is the runner's total memory, not what
  is free now. A sub-agent that could fit later still waits. If the total cannot be read,
  nothing is refused.
- **A copy needs a cloud sandbox.** On other small runners the agent does the work itself,
  or the person picks a larger runner.
- **Passing the test is not a promise.** Leases on one runner share its memory and have no
  limits of their own (§5.5), so a sub-agent may still wait for a neighbour's work.
- **Size is the organization's choice.** A pool meant for chats that use sub-agents needs
  runners with room for them. A pool of small runners is cheaper, and suits chats that
  work alone.

### 5.7 Sign-ins and secrets

**Sign-ins.** A chat runs on its sender's own model account. *Share my agent sign-ins*
on the server's card sends the sign-ins this computer already has for its harnesses. The
server seals them per member and harness, never returns a value, and uses them only for
that sender's own turns. Turning the switch off deletes them. If a sign-in expires, the
chat offers to sign in again and shares the new one.

| Harness | What is shared |
| --- | --- |
| Claude Code | A `claude setup-token` token, or an API key |
| DeepSeek | An API key |
| Kiro | An API key. It has no sign-in that can move to another machine. If the engine asks for a token without one, the runner refuses and the turn asks the person to sign in |

**Sign-ins stay on the server** for the three harnesses above. The harness gets a
placeholder and a loopback address. A model request goes from the agent to the session
host, then to the server, which adds the credential and forwards it to the provider's
fixed address. The lease holds only a signed grant that names the lease, chat, member
and harness.

| Where the credential is added | Verdict |
| --- | --- |
| In the lease, beside the agent | Rejected: a proxy there runs as the agent's own user, so the agent can read it |
| On the runner | Rejected: enough for a container, but in a cloud sandbox the runner is inside the sandbox, as the same user |
| On the server | Chosen. Model traffic then passes through the server, and a turn needs the server: the session host retries for 90 seconds, then the request fails |

- Where other people may run agents on the lease, a grant runs a model only while its
  own member's request in that chat is unanswered.
- Three kinds of sign-in cannot stay on the server: a Strands sign-in, one that needs
  extra variables, and one whose address the person set, such as their own model
  gateway. The harness gets these directly as environment variables, so the agent can
  read them. They are used only in a chat or folder that its owner alone can open. In a
  shared folder the agent does not start, and the person is told why. Sharing a private
  folder stops any agent there that already holds such a sign-in.
- The server never sends the credential to a runner that is too old for this. The person
  is told that the runner needs an update.

**Secrets.** Members can also store secrets for their chats: GitHub, AWS, one variable
or one file. They are mounted only on leases that member alone can run agents on, and
taken back when the lease ends or before it is suspended or saved. The agent can read
them there, which is their purpose.

**Relation to rfc-per-person-execution R5.** R5 says "the Crew never reads a person's
credentials". There, a person has an account and a login on the machine that runs their
turn. A runner has neither, so the credential must be brought to it. A person who does
not accept that shares nothing, and cannot use a harness that needs a sign-in there.

### 5.8 Borrowing a runner for one step

An agent can see which runners it may borrow, send named files to one, run a command
there and bring named files back. This works from a chat on the person's own computer,
and from a chat on a runner while that computer is connected. A chat in a shared folder
cannot borrow, and neither can a session that a chat opens inside its own lease. The
borrowed lease is kept for the chat's next call. It ends when its idle time and hold run
out, or at once when the sub-agent or the runner chat that borrowed it ends. A borrowed
runner gets no sign-in, no member secret and no member token.

### 5.9 Scaling, and cloud sandbox pools

**Scaled by the organization.** A pool publishes how many runners it wants, which ones
hold leases and must not be removed, and which are retired. The organization runs a
small scaler in its own cloud account. It reads those numbers from the server with a
token for that pool, then changes the size of an ECS service or an EC2 Auto Scaling
group with its own cloud permissions. On Kubernetes, KEDA does the same job. The server
never holds a credential for these.

**Cloud sandboxes.** A pool can instead point at E2B, or at a self-hosted service that
speaks E2B's API, such as Perplexity's open-source SPACE. The server then starts one
cloud sandbox per lease and kills it when the lease ends. This is the one case where the
server holds a compute credential. The option not taken is a separately deployed scaler
that holds the key. It gives up the reason to choose E2B, which is that there is nothing
to deploy.

- The provider key is sealed, write-only and never leaves the server.
- A sandbox gets one short-lived, single-use enrollment token.
- A sandbox's own timeout is 10 minutes and is extended only while it is wanted, so a
  server that stops leaves nothing running for long.

**Suspend and resume**. When an idle chat's hold ends, its sandbox is paused rather than
deleted. The runner first stops the agents and takes back their sign-ins and secrets, so
the provider does not store them on disk. The runner's own token remains in the paused
memory and is revoked with the sandbox. Freed memory is not wiped, so traces of what the
runner handled may be there too. The next message brings the same sandbox back, for the
same lease only, and restarts the agents with the sign-ins the server holds then. Files
and the conversation survive. Processes do not. The default is 3 days and 3 chats per
person per pool; 0 days turns it off.

Before each suspension the chat's folder is also saved as a snapshot (§5.4), on by
default. When the sandbox is purged or lost, the chat stays parked on that snapshot for
a set number of days more (14 by default, 0 saves none) and resumes in a new sandbox. A
folder that cannot be saved is suspended without a new snapshot.

**Copies**. An agent can open a session in a copy of the chat's cloud sandbox, so one
set-up serves many sessions. Before a copy gets any credential, a clean-up step ends
every copied process and removes the source's identity, sign-ins, secrets and lease
data. A copy that cannot be cleaned is killed. What the agent itself wrote in its
workspace is kept, including any credential it saved there; it reaches only the same
person. A sandbox can have 8 live copies. The person's computer must be connected to ask
for one, and a shared folder's sandbox is never copied.

### 5.10 Desktops

**The intent is to let an orchestrator use the person's own computer as one of its
runners.** Once a chat's agent runs on a shared runner, it is no longer on that
computer, but some steps still belong there, such as a build on the person's own Mac.
The orchestrator can send that step to the person's computer in the same way as to any
other runner (§5.8).

A connected computer registers as a runner for its own person, and no one else's lease
can be placed on it. The existing connected-computer provider does not cover this. It
links a computer to one gateway and keeps the agent on that gateway, so an agent on a
runner cannot reach the computer through it.

A desktop lease has no container. It runs as the person, in that computer's own sandbox
at the level the person set for their agents, and does not start where that sandbox is
required and missing. An agent borrows a desktop only when it asks for it by name, and a
shared folder may not live there.

It is on by default for each connected server, with a switch on the server's card. The
server's operator controls placement, so connecting a server means trusting it with that
computer (open question 4).

### 5.11 Sharing a folder or a chat

A person shares a sidebar folder or a chat from its right-click menu, with people or
groups on the server. The shared folder has its own lease, and anyone it is shared with
can continue its chats there.

- Each turn runs on its sender's own sign-in.
- One harness session serves a conversation, so everyone continues the same one.
- Sharing does not move the owner's chat. If it runs on their computer it stays there,
  and its prompts and replies are posted to the server. Other people's turns are copied
  back into it.
- A shared folder's lease never gets the members' secrets or a gateway of its own, since
  either would act for several people at once. Its tools run on the computer of the
  person whose turn it is.
- Changing the share shuts a person out at once and ends the turn they are waiting on.
  Losing access through a group takes effect on their next frame. Incognito and
  temporary chats are never shared.

## 6. What changes in core Kiro Crew

| Area | Change | Active when |
| --- | --- | --- |
| Server, runner and scaler | New programs, separate from the gateway | Only when started with their own commands |
| Client | Connects a gateway to a server. Only the Crew's owner can use it | A server is connected |
| Session Environments | Two more providers: one for a chat on a runner, one for a shared folder. Each takes the place of starting a local harness | A chat is placed on one |
| Agent tools | Borrow a runner, manage the person's secrets on the server, and open a session in a copy of the chat's cloud sandbox | Session Environments is on. A copy also needs a cloud sandbox |
| Tools in a lease | Reach the tools on the person's computer | Only in a lease's gateway |
| Remote crews | A lease's gateway is listed as a remote crew, reached through the server | A chat runs on a runner |
| Sub-agent admission | A sub-agent that needs more memory than the runner has is refused at once, not queued (§5.6) | Only in a lease's gateway |
| Website | The provider's settings, the run-location picker, sharing, and a separate portal | A server is connected. The portal ships apart |

The client sits behind Session Environments' existing switches: the developer flag and
its Feature Preview. An LTS build ignores that flag, so it cannot reach any of it.

**Size.** This is a large addition for one feature: a server, a runner, a client and a
web portal. That is the reason for open question 1.

### 6.1 Relation to other RFCs

| RFC | Relation |
| --- | --- |
| [rfc-per-person-execution](rfc-per-person-execution.md) | Separates people on one shared host by OS account. This RFC separates them by lease across many hosts. Neither depends on the other. |
| [rfc-hybrid-remote-execution](rfc-hybrid-remote-execution.md) | Asks how work leaves a local session and who owns memory then. This RFC follows its recommendations: placement is explicit, the remote side has its own memory, and nothing falls back to local silently. |
| [rfc-conductor-remote-dispatch](rfc-conductor-remote-dispatch.md) | Sends workers to a connected crew, which is a whole Crew with its own owner. A runner has none. |
| [rfc-remote-instance-on-fargate](rfc-remote-instance-on-fargate.md), [rfc-remote-instance-on-microvm](rfc-remote-instance-on-microvm.md) | Host one person's whole Crew in the cloud. A runner hosts a chat's agent and no Crew. |
| [rfc-harness-profiles](rfc-harness-profiles.md) (accepted 2026-12-22) | Uses "harness profile" for a second sign-in of a harness on one machine. This RFC's shared sign-ins are a different thing and do not use that name. |
| [rfc-kiro-crew-drops-kiro-cli](rfc-kiro-crew-drops-kiro-cli.md) | Removes the Kiro CLI. A runner starts Kiro on Kiro Crew's own pinned engine: the one in the lease's image, or the runner's own, downloaded if missing. |

## 7. Backward compatibility

Additive. No existing command, config key or provider changes meaning, and a gateway
with no connected server runs none of the client. Its sub-agents queue for memory as they
do today: refusing one that can never fit happens only in a lease's gateway (§5.6).

A server and its clients can be different versions, so the session channel and the lease
API become a contract from the first release that ships them. Runners and lease images
are part of it: one too old to keep sign-ins on the server is refused (§5.7). The
server's database starts as one schema with no upgrade steps. Any other schema number is
refused.

## 8. Security considerations

The boundaries this design adds, and what each party is trusted with:

| Party | Can | Cannot |
| --- | --- | --- |
| Server operator | Read shared transcripts, snapshots, borrowed commands with their output, and the traffic of runner chats, model requests included; use members' sealed sign-ins and secrets, since the server holds the key; run work on connected desktops | Reach a person's own Crew or memory, except what an agent can reach on a connected desktop |
| Runner host | See everything in the leases it runs, with any sign-in or secret sent there; spend an account through a grant while it is valid | See other runners' leases, or act as a member |
| Member | Use what their groups allow | Open another member's lease |
| Agent in a lease | Read its workspace and the secrets given to it, and a sign-in only where the harness needs it as environment (§5.7) | From a container: reach the member token or another lease. A lease without a container has only the runner's OS user as its boundary |

**The widest grant is the desktop.** It exists so that an orchestrator on a shared
runner or in a cloud sandbox can use the person's own computer for a step that has to
run there (§5.10). An agent already on that computer does not need it. The cost is trust
in the server: a desktop lease runs as the person, so a compromised server could reach
whatever that person's agent sandbox lets an agent reach on that computer.

**The gate does not see everything on a runner.** Kiro Crew's gate sees what a harness
asks about and every Kiro Crew tool call. It does not see a tool a harness runs without
asking, and the gateway's OS sandbox is not there. The lease is the hard boundary.

**At rest.** Tokens and session ids are stored as SHA-256 only. Sign-ins, secrets,
provider keys and snapshot keys are sealed with AES-256-GCM under a key kept beside the
database.

**Data that crosses.** Prompts, replies, tool output and model requests of a runner chat
pass through the server. They are stored in the lease folder on the runner. The server
stores them for shared folders and chats, and inside encrypted snapshots. It also keeps
the commands agents ran on borrowed runners, with the end of their output (§2.3).

**Client routes** are refused to Shared Crew teammates on every transport, because the
stored token acts as the owner.

**Audit.** Every change to access, placement, runners, leases, shares and secrets is a
row that names who made it. Stored secrets are never in it. The first 200 characters of
each borrowed command are, so a secret typed into a command would be recorded.

## 9. What has been tested, and what is not built

### 9.1 Evidence

Most of the design has been built and run on a fork. "Stand-in agent" means a scripted
program in place of a real harness. Those runs show that a chat's files come back, not
that a real harness picks up its own conversation.

| Part | What has run | Not tested |
| --- | --- | --- |
| Chats on a runner, sharing and reconnecting | Real server, runners and two gateways driven through a browser, with a stand-in agent. The agent finished its turn while the client was gone |  |
| Harnesses | Claude Code answered from a SPACE sandbox on a real account. Kiro finished a turn in a Docker lease with a stand-in provider | Kiro with a valid key. Any other harness on a real account. DeepSeek's permission requests in a container |
| Isolation | Containers in real Docker, with a stand-in agent. Containers that run containers: one run in Docker |  |
| Suspend, resume and copies | Real SPACE on Kubernetes, with a stand-in agent, including a server stop of 5 minutes | Hosted E2B. Restoring a paused sandbox from storage after the sandbox service restarts has automated tests only |
| Snapshots | Real SPACE, with a stand-in agent: a chat whose sandbox was deleted came back in a new one with its files | Hosted E2B |
| Sign-ins kept on the server | Claude Code, Kiro and DeepSeek in a Docker lease, with a made-up credential and a stand-in provider. The credential was in no process or file | A cloud sandbox. A real provider |
| Scaling by the organization | Deployment templates and the scaler were validated only | Never deployed |
| Desktops | Linux | macOS and Windows |
| macOS runners | A Linux runner that reported macOS facts | A real Mac |
| OpenID Connect and SAML | Automated tests | A real identity provider |
| Load |  | No figure for runners or people per server |

### 9.2 Not currently built in the reference implementation

- Several server processes, or a database other than SQLite. Long polls, session
  channels and sign-in state live in one process, so its restart drops connections,
  which then redial.
- Snapshot storage outside the server's disk.
- CPU, memory, disk or network limits per lease.
- Moving a chat's files when it switches to another runner.
- Copying a sandbox while the person's computer is off.
- Answering permission requests while the person's computer is off, for any harness
  other than Claude Code, Kiro and DeepSeek (§5.6). A Kiro or DeepSeek chat's are
  answered, except those only that computer can decide, such as a tool with one of the
  person's own hooks.
- Reading or writing the person's memory from a runner chat while their computer is off.
- Keeping an unread result longer than a read one (§2.3).
- A time limit on shared transcripts.
- Ending a lease when its chat is closed: it lasts until its idle time and hold run out.
  Deleting the chat for good does end it, unless other work still uses it.
- Keeping a Strands sign-in, or one with extra variables or its own address, on the
  server. Such an agent cannot run in a shared folder (§5.7).

## 10. Alternatives considered

- **Keep the engine on the gateway and add pools to Session Environments.** The smallest
  change, and it keeps memory, approvals and the tool gate where they are. Prototyped,
  and rejected as the end state: it shares machines within one gateway, but chats still
  stop with that gateway, and people with their own gateways cannot share a pool.
- **Host each person's Crew on the server.** Also prototyped. Rejected: it feels really
  unintuitive to switch between crews, and it doesn't give the flexibility for compute
  scaling.
- **Use one remote crew per team.** Works today, keeps agents running with laptops
  closed, and stays the right answer for one shared Crew. Not enough here: it shares
  agents, memory and settings along with the compute, and offers no placement or limits.
- **Runners that dial each gateway directly, with no server.** Rejected: each runner
  would need every person's address and token, nobody could apply limits across people,
  and a runner would lose its only contact when a laptop sleeps.
- **Let people pick pools directly.** Rejected: a pool holding Linux and Mac machines
  could give a chat either, and pool names describe infrastructure, not what a person
  needs. Compute groups answer both.
- **End idle cloud chats instead of suspending them.** Simpler. Rejected because a
  person who returns after lunch finds their files gone.
- **Ship it as an app.** Tenet 8 prefers that, and the portal and settings could be one.
  The launch path, the approval route and the lease's gateway sit on the trust boundary,
  and there is no App Kit seam for replacing where a harness runs.

## 11. Migration plan

There is nothing to migrate. Each phase is independently reviewable and ships with its
spec, and later ones can be dropped. Large phases will need several PRs. Exit criteria
are written as assertions someone else can check.

| Phase | Ships | Exit criteria |
| --- | --- | --- |
| 1. Server and sign-in | Members, OIDC, local accounts, first start, client connect, audit | A gateway connects with PKCE; a wrong verifier spends the code; a disabled member's token stops at once; a gateway with no server imports no server code |
| 2. Runners and leases | Registration, placement, the lease lifecycle, isolation, purge, borrowing a runner for one step | Two members' leases on one Docker runner cannot read each other's files; ending one leaves no container or folder; a restart of the server loses no lease |
| 3. Chats on a runner | Session host and channel, the provider, shared sign-ins, approvals | With a real harness, a turn finishes with the gateway stopped and is shown when it returns |
| 4. Tools with the computer off | The lease's gateway, policy files, member secrets | With the gateway stopped, a chat opens a session and a denied command is still refused |
| 5. Pools at scale | Enrollment tokens, compute groups, scaling, retirement, snapshots, metrics, deploy templates | An ECS or EC2 pool scales from zero for a lease and back, never removing a runner with a lease |
| 6. Cloud sandboxes | Sandbox pools, suspend and resume, copies | On hosted E2B and on SPACE: run, suspend, resume with files, copy, end, and no sandbox left |
| 7. Desktops | The person's computer as their own runner | Another member's lease is never placed there; the switch removes it |
| 8. Sharing | Shared folders and chats, transcripts | A second person continues a shared chat on their own sign-in; a removed person's next message is refused |
| 9. Portal and SAML | The web portal, SAML 2.0 | An administrator sets up a pool and shares it from the portal, and a member who is not one is refused there and by the API; a replayed assertion is refused |

Phases 1 to 3 are the smallest useful set. 4 and 5 build on 3, 6 on 5, 7 on 3, and 8 on
3. Phase 9 needs only 1.

## 12. Open questions

1. **Where should the server live?** Either in this package, so both ends of the session
   contract move together; or as a separate distribution from this repository, so a
   gateway install does not carry it. Recommended: a separate distribution, with the
   client and the contract in core.
2. **Is running the agent on the runner acceptable**, as the one exception to "a session
   environment is a disposable worker" (§5.1)? Phases 3, 4, 6 and 8 depend on the
   answer.
3. **May the server hold a cloud sandbox key** (§5.9), or should a separate scaler hold
   it? Recommended: the server, for this one setting.
4. **Should desktops be on by default** (§5.10)? Recommended: ask when a server is
   connected, since the grant is wide and the person is already making a choice.
5. **Is running the lease's gateway without a sandbox of its own acceptable** when the
   lease is a container (§5.6)? What about a lease without a container on a one-lease
   runner?
6. **Should sharing say that prompts and replies go to the server** before the first
   post, or is choosing *Share* enough? Recommended: say it.
7. **How long should data live by default** (§2.3)? Snapshots are on by default for
   cloud sandbox pools and off for other runner pools. Recommended: keep the first, and
   give shared transcripts an administrator-set limit. Whether other runner pools should
   also save by default, so that work finished overnight survives to the next day, is
   open.
8. **Is adding sign-ins on the server the right way to keep them from agents** (§5.7)?
   Recommended: yes. It protects shared folders and cloud sandboxes alike, at the cost
   of model traffic passing through the server. One container per person was the
   alternative. It separates people but still shows each agent its own sign-in, and
   needs a second way to share the files. Strands is not covered yet, so it cannot run
   in shared folders.
9. **May a request in a shared folder wait while its sender's computer is off**, even
   under Trust or YOLO (§5.6)? Deciding it in the lease would mean keeping several
   people's policies there. Recommended: yes at first.
