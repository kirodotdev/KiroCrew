---
title: Contain a Bot's OS sandbox to its project folder
summary: "A macOS and Linux proof of concept is built on a branch, not on main. Proposes a per-Bot `agents.<name>.sandbox` object (`confine: \"project\"`, a tighten-only `tier` floor, `readonly_dirs`) that denies the whole filesystem by default and limits writable directories to the project, a linked worktree's shared Git directory, the engine's session records and Kiro Crew's audit log (the rest of `~/.kiro`, skills and steering included, is read-only), enforced by Seatbelt denies on macOS and a tmpfs cover on Linux; accepted by the maintainer on 2027-01-01 for Phase 1, with the session-record path open."
status: accepted
author: rostcheck
created: 2026-12-26
last-audited: 2026-12-27
audited-at: f7e7be3fec
doc-pr:
implementation-prs: []
tracking-issues: [63882]
supersedes: []
superseded-by: []
---

# RFC: Contain a Bot's OS sandbox to its project folder

**Status:** accepted. The maintainer (@bolichen97) accepted this design on 2027-01-01 for
Phase 1, with the session-record path through `~/.kiro/sessions` left open as named in
[Security considerations](#security-considerations) and closed by the follow-up tracked in
#63882 ([decision](https://github.com/kirodotdev/KiroCrew/pull/61032#issuecomment-8295966980)).
Nothing is built on main yet; a macOS and Linux proof of concept is on a branch (see
[Evidence](#evidence)), measured at `fe284dd1f8` on rostcheck's fork. RFC reviewed by @rostdavi (AWS) before submission.

## Summary

Give each Bot an optional `sandbox` object in its row of `config.json`:

```json
"agents": {
  "myproj-bot": {
    "workspace": "myproj",
    "sandbox": {
      "confine": "project",
      "tier": "strict",
      "readonly_dirs": ["~/.aws"]
    }
  }
}
```

With `confine: "project"`, the Bot's OS sandbox denies the whole filesystem except what is
argued for below. The Bot's project folder (for example `~/Documents/Source/myproj`) is the
one folder it can write, and its home, temp folder and package caches live inside it. It can
run the system's and installed development tools, read-only. It cannot read
`~/Documents/Source/otherproj`, `~/.ssh` or `~/Library`. It can read Kiro's own folder
`~/.kiro`, but writes there only the engine's session records and Kiro Crew's audit log:
skills, steering, settings and installed code stay read-only. The session records are one
open path to other sessions in the first phase (see
[Security considerations](#security-considerations)).
`readonly_dirs` names folders the owner chooses to let it read. `tier` raises this Bot's
sandbox tier above the host's, never below it. With no `sandbox` object, nothing changes.

## Motivation

### Current state

Every agent process runs in Kiro Crew's OS sandbox (`sandbox.wrap_argv`; Seatbelt on
macOS, the namespace launcher on Linux). The sandbox tier (`agent.sandbox`) decides what is
hidden: Kiro Crew's own state and, at `strict`, the credential homes. Everything else on the
machine stays readable to every agent process, and the owner's home stays writable, on
purpose: the [security model](../../src/kiro_crew/docs/security-model.md) calls that default
"a deliberate trade". `agent.sandbox_readonly_paths` can take write access away from
folders, but it is global (one list for every agent) and it never takes read access away.
`agent.harness_sandbox` can raise the tier for one harness, but not for one Bot.

The file tools refuse sensitive paths, but a shell command reaches any file through
`open()`. As [security](../system-specs/modules/security.md) says, only the OS layer bounds
a subprocess.

### Problems

1. **One Bot can read and write every project.** An owner who keeps projects side by side
   (`~/Documents/Source/*`) and gives a Bot one of them cannot stop that Bot, or a prompt
   injection inside it, from reading or editing the others, or from writing anywhere in the
   owner's home.
2. **No per-Bot setting exists.** The tier and the read-only layer are host-wide. A Bot
   that works on an untrusted repository and a Bot that manages the whole machine get the
   same view of the disk and the same tier.
3. **`strict` is a blunt substitute.** It hides credential homes but leaves every project
   folder open, and it changes every agent on the host.

Related issues: [#23040](https://github.com/kirodotdev/KiroCrew/issues/23040) asks for
OS-enforced confinement of agent shell commands, and
[#7837](https://github.com/kirodotdev/KiroCrew/issues/7837) (multi-root workspaces) asks
how a sandbox boundary should apply across several roots. No open issue asks for a
per-Bot project fence.

## Goals

- A Bot can be contained to its project folder by one setting, enforced by the kernel for
  the agent and every process it starts.
- Containment denies by default. Every access outside the project is listed with the case
  for it: what breaks without it, and why nothing narrower works.
- Outside its project, a Bot writes no skills, steering, settings or code that another
  session, the engine or the gateway loads. The few records it must write in `~/.kiro` are
  listed, each with its case; one of them, the engine's session records, stays an open path
  to other sessions until a follow-up design closes it.
- The standard OS and development tools stay usable without installing anything, read-only:
  a contained Bot can use them but not change or upgrade them.
- A Bot can run at a stricter tier than the host.
- Neither setting ever re-opens a mask or seal of the tier or the operator's read-only layer.
- A Bot whose sandbox settings cannot be applied is refused, never started with less.
- The Bot cannot lift its own settings.

## Non-goals

- A network fence. Containment is about files; outbound calls stay as the tier leaves them.
- Containing sessions that do not run as a Bot (a plain dashboard chat, a template chat).
- Loosening a Bot below the host tier.
- Multi-root workspaces as a product feature (#7837).
- Narrowing what a contained Bot can read inside `~/.kiro` (other sessions' records and
  memory), or narrowing its session records to its own sessions. Both mean moving a Bot's
  Kiro state into its project, a separate proposal.
- Changing any default.

## Design

### Configuration

One optional object, `sandbox`, on the Bot's row:

| Key | Type | Meaning |
|---|---|---|
| `confine` | `""` or `"project"` | `""` (default) leaves the files as the tier does. `"project"` contains the Bot. Any other value reads as `"project"`, with a warning: a security switch nobody can interpret must not read as off. |
| `tier` | `""`, `"standard"`, `"cc"` or `"strict"` | `""` (default) follows the host. Otherwise this Bot's floor (see [Per-Bot tier floor](#per-bot-tier-floor)). `"auto"` reads as `"standard"`, as everywhere else. `"off"` and any unknown value read as `"strict"`, with a warning. |
| `readonly_dirs` | list of paths | Folders a contained Bot may also read (for example a toolchain in the owner's home, or `~/.aws`). `~` is expanded. Setting it without `confine` warns. |

There is no list of extra writable folders: a contained Bot writes to its project and, in
`~/.kiro`, only the records listed in [Kiro's own folder](#kiros-own-folder). A Bot that must
edit two repositories gets a project for each. Parsing lives in
`config/sections_confine.py`.

### The workspace

The workspace is the folder the Bot's session works in (`LaunchHost._spawn_work_dir`); for a
linked git worktree, its shared git folder too, since commits write objects and refs there.
The files that tools would otherwise write into the owner's home go in `<project>/.kirocrew/`,
which Kiro Crew creates before the spawn:

| Folder | Set as | Holds |
|---|---|---|
| `.kirocrew/home/` | `HOME` | Whatever tools write under `~`: shell history, `~/.config/<tool>`, and the package caches below |
| `.kirocrew/tmp/` | `TMPDIR` | Temporary files |

A `.gitignore` containing `*` inside `.kirocrew/` keeps it out of the repository without
editing the owner's own `.gitignore`.

Kiro's and Kiro Crew's own state stays where it is today, in `~/.kiro`, read-only to the Bot
apart from a few listed records (see [Kiro's own folder](#kiros-own-folder)).

### What a contained Bot gets, and why

Everything not listed here is denied: no read, no write, no hardlink. Each line was measured
by running the real engine and common toolchains under a deny-by-default profile on macOS
and Linux ([Evidence](#evidence)).

**Read-write:**

| Path | Case |
|---|---|
| The project, including `.kirocrew/` | The work, and the Bot's home, temp folder and caches. |
| A linked worktree's shared git folder | Without it the Bot can edit but never commit. |
| Device files: `/dev/null`, `/dev/tty`, `/dev/urandom`, `/dev/fd` and the like | Nearly every program writes to `/dev/null` or reads randomness; they hold no data. |
| The engine's session records in `~/.kiro`, the session's own scratch folder and Kiro Crew's audit log | Without them no session starts, or the Bot's tool calls leave no audit rows. Listed leaf by leaf in [Kiro's own folder](#kiros-own-folder). |

**Read-only:**

| Path | Case |
|---|---|
| The OS and installed tools: on macOS `/System`, `/usr`, `/bin`, `/sbin`, `/Library`, `/Applications`, `/opt/homebrew`; on Linux the system tree outside `/home`, `/mnt`, `/media` and the shared temp folders | The owner's tools must work without the Bot installing them. Read-only means the Bot cannot replace a tool the owner later runs outside the sandbox. |
| `/etc` (`/private/etc` on macOS) | DNS, TLS certificates and user lookups. Without it git over HTTPS and every network call fail. It also serves an organisation's managed engine settings (`/etc/kiro/managed-settings.json`). |
| `/private/var/db/timezone` (macOS) | Time-zone data every process reads; without it times show in UTC. |
| `/private/var/select` (macOS) | The link to the active developer folder; without it the `/usr/bin/git` stub does not run at all. |
| The engine's and Kiro Crew's own code: the KAS engine and its Node, the Kiro Crew package, the interpreter | The agent process itself. |
| `~/.kiro` and Kiro Crew's data home, apart from the leaves above | The engine reads the owner's agents, skills, powers, steering and settings from it, and Kiro Crew's MCP servers read their state. See [Kiro's own folder](#kiros-own-folder). |
| `readonly_dirs` | The owner's choice. |
| On macOS, the listing of `/` itself (not below it) | Node aborts at start without it. It shows only top-level names. |
| On macOS, stat only (no contents, no listing) on every folder above an allowed folder, and on `/var`, `/etc`, `/tmp` | `realpath` and `lstat` walk these; Node and Python fail to start without them. |

Each of these is listed in `sandbox_confine_rules.py` with its case.

**Not available, on purpose:**

- **The shared temp folders** (`/tmp`, `/var/tmp`, macOS's per-user `/var/folders`). The Bot
  has its own in the project. A tool that writes to a fixed temp path fails; the measured
  cases were harmless (Java's perf-data file, xcrun's cache, handled below).
- **The owner's home**, apart from `~/.kiro`: other projects, dotfiles, `~/.ssh`, `~/.aws`,
  `~/Library` (browser profiles and cookies, Mail, Messages, keychain files),
  `~/.local/share` (the GNOME keyring on Linux), and the shared tool caches. A Bot that could
  write a shared cache could plant a package the owner later installs outside the sandbox.
- **The Docker daemon socket.** Access to it lets a process start a container that mounts any
  host folder, which ends containment. It is not a folder, so `readonly_dirs` cannot grant it.
- **A Kiro sign-in file.** Under the gateway the engine asks Kiro Crew for a token over its
  ACP connection (`--auth=acp-callback`, `_kiro/auth/getAccessToken`), so the Bot never needs
  to read a credential to sign in.

### The contained Bot's environment

Kiro Crew sets, before the spawn:

- `HOME` and `TMPDIR` as above, and the package managers' locations inside the Bot's home: `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `npm_config_cache`, `PIP_CACHE_DIR`,
  `UV_CACHE_DIR`, `CARGO_HOME`, `GEM_HOME`, and `CLANG_MODULE_CACHE_PATH` (Swift and clang
  otherwise write their module cache to the per-user cache folder and fail).
- The owner's git identity, read by the gateway outside the sandbox and passed as
  `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL`, so a
  commit carries it without the Bot reading `~/.gitconfig`.
- On macOS, the active developer folder's own `usr/bin` first on `PATH`, and `SDKROOT` set to
  its SDK. Apple's `/usr/bin` stubs go through `xcrun`, which writes a cache to the per-user
  temp folder, ignores `TMPDIR` and has no setting to turn the cache off; calling the
  developer tools directly avoids it. Both are read outside the sandbox at spawn.

### Kiro's own folder

Other chats, other Bots, the engine and the gateway load files from `~/.kiro` and the data
home (`~/.kiro/crew`) as instructions or code: skills, steering, powers, settings, agent
specs, hooks, installed apps, and on a managed install the Python packages in
`~/.kiro/crew-venv`, which run outside the sandbox when the gateway next starts. A write
there would carry one project's text or code into sessions outside it. So for a contained
Bot both folders are readable and read-only, and only these leaves stay writable:

| Leaf | Written by | Also read by | Case |
|---|---|---|---|
| `~/.kiro/sessions` | The engine | The gateway, to resume a chat and show its transcript | Without it no session starts. |
| `~/.kiro/logs` | The engine | The owner, for diagnosis | Without it no session starts. |
| `~/.kiro/session-index`, `session-leases`, `session-relationships` | The engine | The engine and the gateway: which session is where, the lease that stops a second runtime resuming the same session, a worker's parent | Without the index no session starts; without the lease and the links, resume and workers go wrong. |
| `<data home>/scratch`, the session's own folder | The engine (its log) and the Bot's tools | The gateway, for files it hands the session | The tier's scratch mask already keeps every other session's folder away. Without it the engine does not start. |
| `<data home>/trust`, `security_events.jsonl`, `security_events.d` | Kiro Crew's MCP servers (the security audit log) | The gateway and the owner | Leaves the tier already leaves writable to in-sandbox code. Without them the Bot's tool calls leave no audit rows. |

Every other write was refused in the measurement ([Evidence](#evidence)) and stays refused:
skills, steering, powers, agents, settings, `crew-venv`, Kiro Crew's skills and hooks, the
data-home root; the engine creating `cloud-cache`, `identities` or `enterprise-management`,
and changing permissions on `~/.kiro`; and the MCP servers' lines in the gateway log, which
the gateway writes for itself. Kiro Crew's existing masks and seals still apply inside both
folders. Memory, lessons, artifacts, the work ledger and cron kept working, because those
writes go through the gateway, which runs outside the sandbox.

What stays open, on purpose:

- **Reading.** A contained Bot can read `~/.kiro` as any agent can today, other Bots' engine
  sessions and memory included (see [Non-goals](#non-goals)).
- **Other sessions' records.** `~/.kiro/sessions` holds every session's record, so a
  contained Bot could still write another session's, which that chat can load when it
  resumes. This is an open path, named in
  [Security considerations](#security-considerations) with the follow-up that closes it.
- **The audit log** stays writable as it is for every sandboxed agent today, with the
  residual the security model already names for its signing key.

On Linux a folder can be bound writable only if it exists, and the engine cannot create one
inside a read-only `~/.kiro`, so the gateway creates the missing folder leaves before the
spawn. A writable leaf that is a link refuses the spawn, since the launcher binds the path
the link resolves to.

### Folders the owner lists

For each `readonly_dirs` entry inside the owner's home, Kiro Crew puts a link at the same
place in the Bot's home: `<project>/.kirocrew/home/.aws` → `~/.aws`. With `HOME` moved, tools
look for their files under the Bot's home, so without the link a listed folder would be
readable but never found. The link sits in the Bot's writable folder and the Bot can change
it, but the sandbox still decides what a target may be, so a repointed link reaches nothing
new.

`readonly_dirs` is also how an owner makes an untested toolchain work: `~/.nvm`,
`~/.pyenv`, `~/.rustup` or `~/go` listed read-only, found through its link. A toolchain that
writes to its own folder (switching versions) fails, which is the intended trade: usable, not
upgradable.

Some tools write next to what they read: the AWS CLI refreshes SSO tokens in
`~/.aws/sso/cache`. A read-only `~/.aws` works with static credentials, not with SSO refresh.
For a Bot that deploys, the existing AWS hand-out after the owner's confirmation
(`aws_vend`) is the route that needs no credential folder at all.

### SSH agent

At the standard tier, Kiro Crew forwards `SSH_AUTH_SOCK` into the sandbox when the spawn can
read `~/.ssh`. The socket lives outside the project, so a contained Bot that cannot read the
keys could still use them through it. A contained Bot gets the forward only when `~/.ssh` is
in `readonly_dirs` and the effective tier leaves it visible.

### Everything the Bot starts is contained too

Containment follows the session tree. A worker the Bot starts through `session_create` on any
template, a subagent, a dispatched session and every process below them run with the Bot's
containment and project, whatever their template or execution record says. Otherwise a
contained Bot could leave its project by starting a worker on another template.

The same holds for a Bot that a contained Bot creates, as
[#63157](https://github.com/kirodotdev/KiroCrew/pull/63157) proposes (a child Bot that
records its creator): the child is contained to its creator's project, whatever its own row
says, and so is everything it starts. A Bot whose creator is a contained Bot but whose
containment cannot be read is refused, not started uncontained.

The Bot is identified by its session key (`crewmate_harness.crewmate_for_session`: its own
thread and workers) or by the `member_id` in the session's execution record
(`execution_context.read_session_execution`: a chat opened on the Bot's name), and from
there down its tree. A session whose Bot has a `sandbox` object takes no pooled process
(`session_allocation_parts.cold_start_reads._session_masks_need_cold_start`) and joins no
shared chat runtime (`providers.chat_share`, refusal `project_confined`), because those
processes were built for another session.

### How it is enforced

**macOS.** `wrap_argv(confine=...)` passes the containment to `sandbox_exec_argv`, which
appends the containment rules after the profile the plan rendered: deny reads, stats and
writes outside the allowed sets above. Seatbelt is deny-wins between deny rules, so appending
denies narrows what the tier and the operator's layer allowed and cannot re-open anything
they denied. The kernel applies the profile to every descendant of the spawn. Seatbelt
cannot redirect a path, only allow or deny it, which is why the environment above points
tools into the project.

**Linux.** `namespace_argv` adds the containment to the launcher plan, and the launcher runs
one stage, `sandbox_launcher_parts/confine_mounts.confine_to_project`, after every crew mask
is placed and confirmed and before the environment scrub, privilege drop and seccomp:

1. Pin each allowed folder by an `O_PATH` descriptor while it is still reachable.
2. Cover `/home`, `/mnt`, `/media` (and the home folder if elsewhere), `/tmp`, `/var/tmp` and
   `/dev/shm` with empty tmpfs mounts.
3. Bind each allowed folder back from its descriptor, shallowest first (a bind copies each
   mount's read-only flag, so the crew masks and seals inside come with it). Remount the
   read-only ones read-only together with every mount beneath them, since the tier mounts
   some folders inside `~/.kiro` read-write and a remount of the top alone would leave
   those writable. The writable leaves of `~/.kiro` are bound after, over the read-only
   copy. `/opt` and any user-writable folder on `PATH` are made read-only the same way.
4. Remount each cover read-only, so nothing can be written into it.
5. Re-enter the working directory by name, which now resolves through the cover, and refuse
   any directory descriptor still open: `..` from one would walk the covered tree.

The rest of the system tree is owned by root, so the Bot already cannot write it. Every mount
fails closed. The cover cannot be unmounted or remounted from inside, for the same reason a
crew mask cannot: the lockdown after this stage. The Docker sockets (`/var/run/docker.sock`,
`/run/docker.sock`) are hidden.

### One mechanism with app agents' home masks

[#62131](https://github.com/kirodotdev/KiroCrew/pull/62131) narrows one spawn below the tier
for an app's own agents: it hides home paths an app lists (`agentHomeMasks`), keeps their
writes to folders it names (`agentWritableDirs`), drops and denies the ssh-agent socket, and
keeps those sessions off pooled processes and shared runtimes. Containment needs the same
plumbing for a different policy. The two should share:

- one per-spawn layer that carries the writable folders, the hidden paths and the socket
  rule from the launch to `sandbox_argv` (#62131's `AppLayer` and `joint_write_layer`);
- one refusal of pooled processes and shared chat runtimes for a spawn that carries such a
  layer, with its reason (`app_home_masks`, `project_confined`);
- one socket rule, which containment already needs for `SSH_AUTH_SOCK`.

The policies stay separate: an app hides a list from an otherwise readable home, while a
contained Bot is denied everything by default. Whichever lands first owns the layer and the
other builds on it; if #62131 merges first, Phase 1 below fills its layer from the Bot's
`sandbox` object instead of adding a second one.

### Per-Bot tier floor

Independent of containment, and usable without it. A Bot's effective tier is the strictest of
the governance floor (`sandbox.min_level`), the host tier (`agent.sandbox`), the harness floor
(`agent.harness_sandbox`, which applies only to the harnesses Kiro Crew enforces) and the
Bot's `tier`. The Bot floor is applied where a session's tier is chosen, right after the
harness floor and with the same clamp (`_clamp_sandbox_mode_to_floor`), and it applies to
every harness, KAS included. It never loosens.

What it adds:

- **For a Bot that is not contained:** a whole-machine Bot can run at `strict` while the
  owner's own chats stay at `standard`.
- **For a contained Bot:** a credential folder stays hidden even when it is listed in
  `readonly_dirs`. At `strict`, listing `~/.aws` gives nothing; at `cc`, only `~/.aws/config`.

On a `strict` host no Bot can read `~/.aws`; a Bot that deploys there uses `aws_vend`.

It lands as its own pull request (see [Implementation plan](#implementation-plan)). Related:
[#56765](https://github.com/kirodotdev/KiroCrew/pull/56765) (an app opening its chat at a
stricter tier) raises the tier for one chat; this raises it for one Bot, through the same
clamp.

### Refusals

A Bot's spawn is refused (`ConfinementRefused`, or the launcher's `BLOCKED` exit) when:

- `agent.sandbox` is `off` and the Bot is contained or sets a `tier`, or the spawn would be
  delegated to kiro-cli's internal sandbox;
- the host or backend cannot apply it (Windows, or a host with no Seatbelt or namespace
  backend);
- the spawn is a nested passthrough inside another sandbox, which cannot be narrowed;
- the session names a Bot whose row is contained but carries no Bot identity
  (`member_id`), so Kiro Crew cannot tie the session to it;
- the session has no project folder, or a `readonly_dirs` entry is missing or relative;
- the project folder is the whole home, a top-level folder such as `/Users` or `/home`, or
  holds the data home (containing the Bot to it would contain nothing).

### The Bot cannot lift it

`config.json` and `config.local.json` are already read-only to every sandboxed process
(`sandbox_leaves`), so a Bot cannot edit its own `sandbox` object. A hand edit to either
file while the gateway runs is held for the owner's review (`kirocrew config pending`). The
settings are read at each spawn, so a change applies to sessions started after it.

## Evidence

The proof of concept is the branch
[`poc/bot-project-containment`](https://github.com/rostcheck/KiroCrew/tree/poc/bot-project-containment)
on a fork, built on `fe284dd1f8`; its second commit makes `~/.kiro` read-only. The
references to existing code in this document were checked again at `f7e7be3fec`.

**Live gateway runs.** The proof of concept, run through a real gateway:

- **Through a running gateway, macOS:** an isolated gateway from the checkout (its own data
  home and port). A contained Bot, asked in a headless chat to run `cat in.txt`,
  `cat ../other/secret.txt` and `ls ~`, printed the project file and got
  `Operation not permitted` for the other two; the same turn uncontained printed the sibling
  file.
- **Through a running gateway, Linux** (a Docker container on Docker Desktop's Linux VM, with
  the pinned Linux KAS engine): the contained Bot printed the project file and got
  `No such file or directory` for the sibling; uncontained, it printed it. Unmounting or
  remounting the cover from inside was refused.

**Inventory under deny-by-default.** The real KAS engine and common toolchains run under a
profile that allows only the project, the OS and tools read-only, and `/dev`, with the
environment above. Every denial was collected (macOS: the sandbox log; Linux: `strace` of
failed file calls, contained versus plain). The engine ran as the gateway runs it
(`--auth=acp-callback`), so the sandboxed process read no credential file.

- **macOS:** the engine's turn, git, a Python venv with pip, npm and Node, uv, Rust with a
  crate download, clang, Swift, Java, Ruby with a gem install, CMake, kubectl and curl all
  worked. Reading a sibling project and writing to `/tmp` or the owner's home were denied.
  The only additions the tools needed are the macOS lines in the read-only table above, plus
  `CLANG_MODULE_CACHE_PATH` for Swift and the developer-folder `PATH` for xcrun.
- **Linux** (the same workload plus an engine turn, under bubblewrap): everything worked with
  no exception beyond the system read-only, the project and the engine's code; every
  remaining failure was an optional lookup (Node's module search, git's parent-repository
  search, absent locale and `/etc` files) or a harmless write into the read-only system
  (Python's bytecode cache).
**Signed-in gateway runs.** An isolated gateway on a regular install of the proof of
concept, signed in to Kiro, with a contained Bot and an uncontained one, on macOS and in a
Linux container:

- Everything in the Phase 1 exit criteria below held on both, apart from three: the
  missing-identity refusal, which the proof of concept does not have yet; child Bots, which
  do not exist yet (#63157); and `file_send`.
  Reads of a sibling project, `~/.ssh`, `~/.aws` and `~/Library` and writes to `/tmp` and
  the owner's home failed; git with the owner's identity, a venv with pip and `npm install`
  worked; nothing under the owner's home outside `~/.kiro` changed. The contained Bot got no
  `SSH_AUTH_SOCK`. A chat resumed after a gateway restart, with its containment. Memory,
  lessons, memory search, artifacts, the work ledger and cron worked. A worker started
  from the Bot's own thread was contained to the same project. With `agent.sandbox` off,
  the contained Bot was refused. The uncontained Bot was unchanged.
- **`~/.kiro` read-only.** With no write allowed in `~/.kiro` or the data home, signed-in
  turns were run and every write denial was collected, one round at a time, until the Bot
  worked. The result is the table in [Kiro's own folder](#kiros-own-folder). On Linux the
  first run found the tier's own read-write mounts under `~/.kiro` left writable; the
  launcher now remounts every mount beneath a read-only folder. After that, writes to
  skills, steering, `crew-venv`, agents, settings and the data-home root failed on both
  platforms, for the Bot and for its worker.
- **`file_send` fails.** A contained Bot's MCP server copies the file into the outbox it
  works out from `HOME`, which is inside the project, and the gateway refuses a path outside
  its own outbox. Phase 1 fixes this so that the gateway, not the Bot, puts the file in its
  outbox; no folder outside the project becomes writable.
- **Not yet measured:** toolchain managers not installed on the test machine (nvm, pyenv,
  Go, Volta); full Xcode builds.

## Implementation plan

Each phase is one pull request, opened after this document is accepted, in this order. Each
builds on the one before it.

**Phase 1: Containment and inheritance on macOS.** The `sandbox` object (`confine` and
`readonly_dirs`), the Seatbelt rules for deny by default, `~/.kiro` read-only with its
listed leaves, the workspace folders and environment, links for listed folders, the SSH
forward rule, the Docker denial, the launch, pool and sharing hooks, inheritance down the
session tree (workers, subagents, dispatched sessions and child Bots), the `file_send`
hand-off, the refusals, tests, the spec section in `security.md` and the user doc in
`configuration.md`. Inheritance ships with containment, so a contained Bot can never start an
uncontained worker. A contained Bot on any other platform is refused. Exit criteria, on macOS:

- a contained Bot's shell can write only inside its project and the listed leaves of
  `~/.kiro`; writes to `/tmp`, the rest of the owner's home, and `~/.kiro`'s skills,
  steering, settings, agents and `crew-venv` fail;
- it cannot read a sibling project, `~/.ssh` or `~/Library`;
- git (with the owner's identity on commits), a Python venv with pip, and `npm install` work
  in the project, and nothing under the owner's home outside `~/.kiro` changes;
- a contained Bot gets no `SSH_AUTH_SOCK` unless `~/.ssh` is listed;
- a contained Bot's sessions resume and show transcripts, and its MCP tools work, `file_send`
  included, as an uncontained Bot's do;
- a worker the Bot starts through `session_create` on another template, and a child Bot it
  creates, are contained to the same project; a child whose containment record cannot be
  read is refused;
- a Bot row with `confine: "project"` that Kiro Crew cannot tie to a Bot identity is refused,
  not started uncontained;
- with `agent.sandbox` set to `off`, a contained Bot's session is refused;
- a Bot with no `sandbox` object is unchanged.

**Phase 2: Containment on Linux.** The namespace launcher stage. Exit criteria: the Phase 1
criteria hold on Linux (WSL2 included), and the cover cannot be unmounted or remounted
writable from inside.

**Phase 3: Per-Bot tier floor.** The `tier` key and the clamp. Exit criteria: a Bot with
`tier: "strict"` on a standard host cannot read `~/.aws`, even when a contained Bot lists it;
its children carry the same tier; `agent.sandbox` set to `off` with a Bot `tier` refuses the
session.

**Later: Dashboard.** Controls for the `sandbox` object in the Bot's settings, written through
the existing config API, with the effective tier shown.

**Later: Windows.** Blocked on [Open question 1](#open-questions). Until then Windows refuses
a Bot with a `sandbox` object.

## Backward compatibility

With no `sandbox` object, nothing changes. Existing configs have no such key and load as
before. Removing the feature later is a revert: the key would be ignored by the loader,
which is the existing behaviour for an unknown key.

## Security considerations

- **Deny by default.** Every access outside the project is listed above with its case; a new
  one needs a case of its own.
- **Only narrows.** The rules are appended denies (macOS) or covers and binds under the
  tier's masks (Linux), and the Bot floor only raises the tier, so no combination re-opens a
  crew mask or seal.
- **Fails closed.** Every case where the settings cannot be applied refuses the session.
- **Shared instructions and code are not writable.** Outside the project a contained Bot
  writes only the engine's session records, its own scratch folder and the audit log, so it
  cannot plant a file that runs later outside its sandbox or that other sessions load as
  instructions: not in a shared cache, a tool folder, the owner's home, skills, steering,
  settings or `crew-venv`.
- **Open path: other sessions' records.** `~/.kiro/sessions` holds every session's record,
  and a contained Bot can write another session's. When that chat resumes, the engine can
  load its record (see "Resume guard" in [providers](../system-specs/modules/providers.md)),
  so text a contained Bot planted there can reach a session outside its project. The first
  phase accepts this. A follow-up design, tracked in #63882, closes it by giving each
  contained Bot's engine records of its own sessions only (moving a Bot's Kiro state into its
  project, see [Non-goals](#non-goals)).
- **What the owner lists is readable.** A folder in `readonly_dirs` is readable to the Bot
  unless the effective tier hides it; `tier: "strict"` makes the credential fence hold
  whatever is listed.
- **The Bot can tamper with its own `.kirocrew/`.** It holds the Bot's home and temp folder,
  writable by design. Kiro Crew's own records about the Bot (audit, approvals, its spec) stay
  where they are and stay read-only or hidden to it.
- **`~/.kiro` is read-only, not private.** A contained Bot can still read it as any agent
  can today, other Bots' engine sessions included, and can write another session's record
  in `~/.kiro/sessions`. Kiro Crew's masks and seals there are unchanged.
- **Canonical paths on Linux.** Only canonical paths are bound back, so a symlinked spelling
  of an allowed folder does not resolve inside the cover; the agent reaches the folder by its
  real path.
- **Path rules on macOS.** Seatbelt rules match paths. A same-user process outside the
  sandbox could rename a folder into an allowed path; the agent inside cannot, because
  everything around the project is write-denied.

## Alternatives considered

- **Deny only the owner's personal folders, allow the rest of the home.** Simpler to list,
  but the home also holds browser profiles and cookies (`~/Library`), keyrings
  (`~/.local/share`) and shared tool caches a Bot could plant a package in. Deny by default
  makes each allowance explicit instead.
- **Extend `agent.sandbox_readonly_paths`.** It is host-wide and write-only; making it
  per-Bot and adding a read deny would turn a simple list into the same feature with a
  harder name.
- **A new sandbox tier (`project`).** A tier is ranked and host-wide, and the governance
  scale would need a new rank. Containment (which folders) is a separate question from the
  tier (which credentials), and an owner wants both "strict and contained" and "standard and
  contained". The Bot floor gives the per-Bot tier without a new rank.
- **A per-Bot tier that can also loosen.** It would let one Bot's settings undo the host's
  choice, which the governance rules never allow.
- **Extra writable folders per Bot.** Convenient for a Bot that spans two repositories, but
  every writable folder outside the project is a place the Bot can leave something behind.
- **A tools agent.** One trusted Bot installs and upgrades shared tools, and contained Bots
  ask it through an owner-approved request (`owner_actions`). It gives one audited writer for
  shared tool state, but the requests are untrusted input, an install runs package scripts
  with the tools agent's access, and every new tool costs a round trip. Read-only tools and
  per-project caches cover the need without it.
- **The file tools only.** They already refuse sensitive paths, but a shell reaches every
  file; only the OS layer holds.

## Open questions

1. **Windows.** Kiro Crew has no OS sandbox of its own on Windows yet (#23040 asks for one).
   Is a Windows phase in scope once it exists, or does Windows refuse a Bot with a `sandbox`
   object for good?
2. **Docker.** Should a later, explicit opt-in let a contained Bot reach the Docker daemon,
   stating that it ends containment, or is Docker out of scope for contained Bots?
