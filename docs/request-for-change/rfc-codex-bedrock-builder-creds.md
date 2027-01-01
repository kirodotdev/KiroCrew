---
title: Bedrock credentials for a masked Codex -- the gateway runs the credential export outside the mask and hands Codex a short-lived credential
summary: "Only the export note of its 5.4 is built, in [#59853](https://github.com/kirodotdev/KiroCrew/pull/59853) (`credential_mask_export_note`, `_MASKED_CREDENTIAL_EXPORT_RE` in `providers/acp_runtime_start.py`); the exporter and hand-out are not. Answers [#55444](https://github.com/kirodotdev/KiroCrew/issues/55444). Maintainer bolichen97 chose option A on 2026-12-25 in [the decision on #55445](https://github.com/kirodotdev/KiroCrew/pull/55445#issuecomment-8080286604): merge as a draft. Accepted 2026-12-29 by maintainer bolichen97 in [the decision on #62078](https://github.com/kirodotdev/KiroCrew/pull/62078#issuecomment-8197122999), with the defaults for open points 6 (no seal) and 7 (the first yes on the owner card, bound to the program files). Verified at `309430cc1c` (first at `d265d5dd5f`): Codex runs under a credential mask that hides `~/.midway` and all of `~/.aws` but `config` on every platform (`adapter_hidden_credential_dirs`, `ADAPTER_EXPOSED_CREDENTIAL_LEAVES` in `agent_sdk/tool_gate.py`), so a Codex credential export command that needs a hidden sign-in store cannot mint Bedrock credentials and every turn fails, and `_with_credential_mask_note` matched only `failed to load aws credentials` before #59853. Proposes that the gateway runs the owner-named export command outside the mask and hands Codex the short-lived result through the existing `aws_vend` hand-out route, with a clearer failure note."
status: accepted
author: buluoray
created: 2026-12-18
last-audited: 2026-12-29
audited-at: 309430cc1c
doc-pr: 55445
implementation-prs: [59853]
tracking-issues: [55444]
supersedes: []
superseded-by: []
---

# Bedrock credentials for a masked Codex

## 1. Summary

Codex in Kiro Crew runs under a credential mask: its whole process tree cannot
read the stores on the read floor, `~/.aws` (except `~/.aws/config`) and
`~/.midway` among them (`adapter_hidden_credential_dirs` in
`agent_sdk/tool_gate.py`). A Codex build that signs Bedrock requests with
credentials from a **credential export command** it runs itself (codex's
`model_providers.<id>.aws.credential_export`) runs that command inside the
same mask. When the command needs a store the mask hides, it cannot mint
credentials, and every turn fails.

This RFC proposes that the gateway, which is not masked, runs the export
command the owner named, and hands the masked Codex the resulting short-lived
credential through Kiro Crew's existing AWS hand-out route (`aws_vend`). Codex
is pointed at the hand-out helper instead of the original command. The mask
does not change. #59853 built the first part of the clearer failure text: a
note that names the mask when an export fails (5.4).

## 2. Motivation

Reported in Slack on 2026-12-18 (internal edition 0.16.0.5, Windows): every
new Codex chat on a Bedrock model is silent for about 60 s, then fails with
`Codex turn failed.` and `codexErrorInfo: "other"`. The same Codex answers in
2 s from a terminal.

What the code shows (public main 14a8d20723, re-checked on 309430cc1c):

- The reporter's Codex gets Bedrock credentials from a credential export
  command that needs a sign-in cookie kept under `~/.midway`.
- The mask hides `~/.midway` from Codex's tree on every platform. On Windows the
  same list is applied by the Windows harness mask (`acp/launch.py`
  `_windows_mask_argv`), at Low integrity.
- So the command cannot mint fresh credentials inside Crew. A fresh sign-in
  does not help: the cookie it writes is the file that is hidden.
- codex runs an export command with a 30 s default timeout
  (`timeout_ms`, default 30000). Two attempts match the 60 s the reporter saw.
  This part is an inference (open point 1).
- codex-acp answers a failed turn whose error has no message with the fixed
  text `Codex turn failed.` (`getTurnFailure`, codex-acp 2.15.0, the current
  pin, as in 2.13.0). We captured codex-acp 2.15.0 over codex 0.177.4 and
  0.179.0 on Linux on 2026-12-29, with the export exiting or hanging. No
  capture gave that bare text. codex retries five times, then writes the
  reason as the turn's text, and Crew raises that text as the turn's error
  (frames in `test/test_codex_terminal_error_fidelity.py`). Why the
  reporter's Windows build shows the bare text is not known (open point 1).
- Before #59853, Crew's mask note (`_with_credential_mask_note` in
  `providers/acp_runtime_start.py`) matched only `failed to load aws
  credentials` and gave `credential_process` advice that does not fit an
  export command. #59853 added the export note (5.4).

The same failure class was reported twice before on other platforms
(`AWS credential export command exited with exit status: 1`, 2026-10-29 and
2026-12-07). There it shows up only once the command's own disk cache of
credentials has expired.

Today there is no supported way to use such a Codex in Crew. The design note
in `credential_mask_auth_note` says Bedrock via Codex needs a
`credential_process` that reads nothing under the hidden paths, which a
cookie-based export cannot satisfy.

## 3. Goals

- A masked Codex whose Bedrock credentials come from an export command gets
  working credentials, with the mask unchanged.
- The command text the gateway runs comes only from the owner, typed on a
  card, never from a file the masked child can write. The gateway refuses a
  program or a named file in the folders 5.3 lists; 6.2 states what it does not
  cover.
- Within the limits 6.2 states, nothing the child can read or call gives it
  more than short-lived AWS credentials of the identity the owner's own export
  command returns.
- A failed or timed-out export tells the user why, in the chat, on every
  platform.

## 4. Non-goals

- Exposing `~/.midway`, `~/.aws/credentials` or any other hidden store to Codex.
- Running Codex without its mask (that is #50977, parked).
- Raising any timeout.
- Other harnesses. The route is written so another masked harness with the same
  need could use it later; none is wired here.
- Any Amazon-internal integration in the public core. The core sees an
  owner-named command and its `credential_process`-format output, nothing else.

## 5. Design

### 5.1 Parts

| Part | Where it runs | What it does |
|---|---|---|
| Owner setting | Gateway-owned `config.json`, which sessions cannot change (6.2) | Names the export command (stored as the program's resolved full path) and its arguments. The owner types it on a card that starts empty (5.2 step 1). |
| Exporter | Gateway, outside every mask | Runs the named command as the owner, reads one `credential_process` JSON, keeps it in memory until 5 min before `Expiration`. |
| Hand-out listener | Gateway (`aws_vend/listener.py`) | Existing. Serves a request that carries the spawn's live hand-out bearer. Gains one identity kind: "Codex Bedrock export". |
| Helper | Inside Codex's tree (`aws_vend/helper.py`) | Existing. Asks the listener and prints the credential. |
| Codex override | Codex spawn (`acp/harness/codex.py` `apply_spawn_env`) | Adds `model_providers.<id>.aws.credential_export = {command: <helper>, args: [...]}` to the `CODEX_CONFIG` table Crew already builds, only when the owner setting exists. An operator's own `CODEX_CONFIG` still wins, as today. |

### 5.2 Flow

1. Owner applies the card once. The card starts empty: the owner types the
   command and its arguments, and the Codex provider id (filled with
   `amazon-bedrock`, which the owner can change). Nothing is read from Codex's
   `config.toml`, not even as a hint, because the masked child can write that
   file. The card asks in plain words for the command that prints Bedrock
   credentials when the owner runs it in their own terminal. Before Apply, the
   card shows the whole command with its arguments and the resolved full path of
   the program, and runs the path checks in 5.3.
2. A Codex spawn on a served host (5.5) gets the bearer and the override.
3. A turn needs credentials. Codex runs the helper. The helper asks the
   listener with the bearer.
4. The listener hands out only an identity that is already confirmed. For this
   kind the confirm is the owner's stored yes (open point 7), not a record in
   `aws_vend/state.py`. It counts only while the command, the program file and
   its file arguments match what the yes stored. The listener itself asks
   nobody: with no confirm on record it refuses at once (`not_confirmed` in
   `aws_vend/handout.py`), so a scheduled run with no confirm gets nothing. For
   `aws_access`, a person's yes counts for every chat of this gateway until it
   stops. A yes from a chat's Trust or live YOLO counts for that chat only
   (`aws_vend/hold.py`). The helper's request is not a tool call, so that hold
   never sees it, and no approval mode can answer for this kind. Open point 7
   proposes that its first yes is given on the owner card itself.
5. The listener asks the exporter. The exporter returns its cached credential,
   unless a withdraw or a change dropped it (open point 7), or runs the
   command (outside the mask, with the gateway's own environment, never the
   spawn's, and its own timeout).
6. The helper prints the credential. Codex signs the request.

### 5.3 Rules

- The command comes only from the gateway-owned setting. Codex's own
  `config.toml` sits in `CODEX_HOME`, which the masked child can write, so it is
  never a source the gateway runs from, and never a source for the card.
- A bare program name is stored as its resolved full path at Apply, so a later
  change to `PATH` cannot swap the program.
- At Apply, and again before every run, the gateway resolves links and refuses
  the program, or any argument (or the value of an `--opt=value` argument) that
  names an existing file or folder, when it sits inside `CODEX_HOME`, the
  project, scratch or the system temp folder. The run does not start in one of
  those folders either. A refusal names the path and says what to do: name a
  program installed outside those folders. The gateway then runs the exact
  resolved path it checked, never a fresh lookup.
- A credential with no `Expiration` is refused, as `aws_vend` refuses one today.
- No secret is logged, recorded, or returned to a tool. Errors name the command
  and the exit status only.
- The hand-out goes only to a process inside the engine's own process tree,
  the existing `aws_vend` check.
- No new network listener. The listener stays the owner-only local socket.

### 5.4 Failure text

Built in #59853 (merged 2026-12-29, `8a84a57701`), all in
`providers/acp_runtime_start.py`:

- `_MASKED_CREDENTIAL_EXPORT_RE` matches
  `AWS credential export command (timed out|exited)`. It is its own pattern.
  #59853 did not change `_MASKED_CREDENTIAL_AUTH_RE`.
- `credential_mask_export_note` names the hidden stores. It also names the two
  ways off Codex: a bot's own Agent harness setting, or Settings → Agent
  Harness and then a new chat.
- `_masked_credential_failure` picks the note. The failure's own text decides
  first. Only when it names neither failure does the stderr tail decide, and
  there the later match wins.
- One shared function, `_with_credential_mask_note`, serves the turn path
  (`acp/session_provider.py`) and the start paths.

Dropped: reading `_meta.codex.error` when the answer is a bare
`Codex turn failed.`. No capture showed the bare text, so #59853 does not
handle it. So the reporter's case, which showed the bare text, still gets no
mask note.

Left for PR 1 (section 9): with the owner setting absent, the note points at
the card. With it present and the export failing, the note names the
exporter's exit status.

### 5.5 Governed hosts (decided)

Decided by the maintainer on 2026-12-22, option A
([ruling](https://github.com/kirodotdev/KiroCrew/pull/55445#issuecomment-7965724271)).

Today `resolve.host_is_served` says no on every governed host, and no where
the effective sandbox tier is not `standard` (checked on main 793f2b21f8).
For the "Codex Bedrock export" kind only:

| Host | Served? |
|---|---|
| No governance policy, tier `standard` | Yes, as today. No scope is needed. |
| No governance policy, tier raised | No, as today |
| Governed, policy does not turn the new scope on | No (the default) |
| Governed, policy turns the new scope on, tier `standard` | Yes |
| Governed, scope on, tier raised | No |

- The new policy scope is off by default. Only the host's own policy turns it
  on; no owner setting or card can.
- The tier check stays: a governance floor that raises the tier confines the
  gateway's own runs, and an export there would leave that confinement.
- The scope serves this kind only. `aws_access` and every other hand-out kind
  stay not served on a governed host.
- On a host that turns the scope on, a masked Codex gains only what 6.1 lists:
  short-lived credentials for the owner's own identity, through `aws_vend`,
  once that identity is confirmed (5.2 step 4).

## 6. Security considerations

Builder-security checked: the change adds no listener, no bind and no new
auth mechanism. It adds one owner-only record, the owner's stored yes, written
through a route beside `/api/aws/consent` with the same dashboard owner auth
(open point 7). It reuses the hand-out bearer and the owner-only socket that
`rfc-aws-owner-granted-access.md` and `rfc-host-credential-vending.md`
already designed. The new piece is a gateway-side command run, so the rules
above keep the command text and the folders 5.3 lists out of the child's reach;
6.2 states the rest.

### 6.1 What a masked Codex can already reach today

| Reach | Today | After this RFC |
|---|---|---|
| `~/.aws/config`, and any `credential_process` in it that reads no hidden store | Yes (read-only copy, `ADAPTER_EXPOSED_CREDENTIAL_LEAVES`) | Same |
| Its own `CODEX_HOME`, project, scratch | Read and write | Same |
| AWS credentials for an owner profile, once confirmed (a person's yes, or that chat's Trust or live YOLO) | Yes on served POSIX hosts (`aws_access` + hand-out) | Same |
| Network | Not limited by the mask | Same |
| An export command's own on-disk credential cache outside the hidden stores | Readable, so the same identity's credentials already reach Codex while that cache is fresh | Same |
| `~/.midway` cookie, `~/.aws/credentials`, SSO caches | No | No |
| Short-lived Bedrock credentials of the identity the owner's export returns | Only from a fresh cache, by luck of timing | Yes, once the owner allowed that command, program and identity (5.2 step 4, open point 7), until the owner withdraws it. A credential already handed out stays valid until its own `Expiration` |

Within the limits 6.2 states, the only new reach is short-lived AWS credentials
of the same user's identity, the one the owner's own terminal Codex uses, behind
the owner's stored yes for that command, its program files and that identity
(5.2 step 4, open point 7). The cookie, which is a bearer credential for every
SSO-gated service, stays hidden.

### 6.2 Threats

- **Child rewrites the command.** The command lives only in the gateway's
  `config.json`, which a child cannot change; changing it needs a card the
  owner applies. One Linux exception: the seal on `config.json` is a per-file
  bind, and the kernel detaches it when the gateway next saves that file, so a
  child spawned before that save can write the name again until it respawns.
  A second check covers this case: every gateway save also keeps its own bytes
  as the endorsed copy (`config/loosening_provenance.py`), and the gateway
  loads that copy whenever the file on disk differs. The child's rewrite stays
  pending, is listed in Settings > Security, and is never run. The only
  changes taken without a person are the look-and-feel and usage-data keys
  in `_OLDER_WRITER_KEYS`, and this setting is not one of them.
- **Child writes the stored yes.** A child that could write it would copy the
  true command and identity in and skip Allow, so the store's write protection
  carries this design. Stopped by sealing the store's directory, not the file,
  and hiding it from the masked child (open point 7). On Windows the data home
  is never labelled Low.
- **Child plants the command the card proposes.** The child can write Codex's
  `config.toml`, so a card filled from it would turn one owner click into a
  child-chosen setting. Stopped by 5.2 step 1: the card starts empty, reads
  nothing from that file and asks for the command that works in the owner's own
  terminal; the owner sees the whole command and the program's full path before
  Apply.
- **Child changes what the approved command runs.** If the approved program,
  or a file or folder an argument names, sat in `CODEX_HOME`, the project,
  scratch or the system temp folder, the child could replace it and the gateway
  would run the child's code unmasked. Stopped by 5.3 for those folders: the
  program is stored as its resolved full path, links are resolved, such a path
  is refused at Apply and before every run, and the run does not start there.
- **Child changes a program in the rest of the home folder.** On Linux and macOS
  the child can also write other folders in the home at every tier,
  `~/.local/bin` among them. `docs/system-specs/modules/security.md` lists
  `~/.local/bin` and Python's user `site-packages` among the paths no seal
  covers. With point 6's "no seal" and a yes that outlives a restart, a child
  could rewrite such a program and then cause the gateway to run it unmasked.
  Narrowed, not stopped, by the fingerprint in the stored yes (open point 7).
  The gateway hashes the program file and each file argument before every run,
  and runs nothing when one changed. That covers only the files named on the
  command line. Many tools in the home are a small entry file that runs code
  from elsewhere: a shim that starts a binary in another folder, a
  user-installed Python script that imports from user `site-packages` (where
  Python also runs any `.pth` file at start), or an npm script that loads
  `node_modules`. A script's `#!` interpreter, modules beside a script, and
  config the program reads under `~/.config` or dotfiles are not hashed either.
  A child that can write any of those still makes the gateway run its code
  unmasked, with nobody asked. The fingerprint also shows only that a file is
  unchanged since Apply, not that the owner wrote it: a child that changed it
  before Apply gets its version approved. This RFC seals nothing new (open point
  6). On Windows the child runs at Low integrity (`_windows_mask_argv`), and
  Windows refuses a Low process a write to a file at the default Medium label,
  so a program installed the usual way is out of its reach.
- **Limit: what the program loads.** Files the program loads by itself (its own
  libraries, config or plugins) are not checked, as the bullet above lists.
  Trusting the program does not help when those files sit where the child can
  write. On Linux and macOS, the safe case is a program whose files all sit
  outside the home folder, for example under `/usr` or `/opt`.
- **Limit: arguments the fingerprint does not see.** A folder argument (such as
  `python3 ~/tool/` with a `__main__.py`), an argument that names no file at
  Apply but gets one later (`--config ~/.config/x`), a module name (`python3 -m
  pkg`) and a short form like `-c/path` are not hashed. One option for PR 1:
  record "absent" for each argument that looks like a path, treat a file that
  appears there later as a change, and refuse folder arguments in the home
  folder. The run starts in a fixed working folder that the child cannot write,
  so a relative argument cannot point at the child's files.
- **Limit: a swap between the check and the start.** The gateway hashes a file,
  then starts the program, which opens the file again by its path. A child that
  swaps the file in between runs its own code. One option for PR 1 on Linux:
  hash the program from an open file descriptor and start it from that same
  descriptor (`fexecve`), so a later swap does not change what runs. For a
  script, the kernel then hands the interpreter that same open file, but only if
  the descriptor is not close-on-exec. The interpreter itself, and file
  arguments, are still read again by path, so the window stays for those. macOS
  has no `fexecve`.
- **Child asks for a different identity.** The listener serves one identity
  per kind; the export kind has no argument.
- **Another local process asks.** Refused by the bearer and the peer check.
- **Credential outlives the need.** Bounded by the export's own `Expiration`.
  The in-memory cache dies with the gateway. A withdraw, a changed command or
  a changed program drops it. A credential already handed out stays valid
  until its `Expiration`.

## 7. Open points

Accepted 2026-12-29 by maintainer bolichen97, with the defaults for points 6
and 7 below: [the decision on #62078](https://github.com/kirodotdev/KiroCrew/pull/62078#issuecomment-8197122999). Point 4 is a live check on the reporter's build and did
not block acceptance.

1. **The Windows hang.** On mac and Linux the reported export exits 1 under the
   mask. On Windows it seems to hang until codex's 30 s timeout, twice. Why
   (the Low-integrity child failing to write a cache or a launcher's state?)
   is not shown. It matters for the failure text, not for the design: with
   this RFC the command no longer runs at Low integrity. Two more things are
   not known. On Linux, codex-acp 2.15.0 gave the export's reason as the
   turn's text after five retries, not the bare `Codex turn failed.` the
   reporter saw. And five retries do not fit 60 s with a 30 s timeout per
   attempt. Both need the reporter's build.
2. **Windows transport.** `aws_vend/listener.py` is POSIX-only (`AF_UNIX` plus a
   peer-credential check), and `wiring.apply` skips non-POSIX hosts. Windows
   needs an owner-only named pipe with a Low mandatory label so the Low child
   can connect, and a peer check by client process id and process tree. The
   reporter is on Windows, so this is part of the first release, not a later
   one. The pipe facts come from phase 0 of `rfc-windows-agent-channel.md`,
   in its section 11.2 as #57672 (open) adds it. Main's copy does not have
   that section yet. Phase 0 measured on Windows Server 2022. That RFC's 5.2
   descriptor puts a Low label with no-write-up and no-read-up on the pipe.
   Such a pipe admits a Low client read-write and refuses Untrusted and
   AppContainer clients. With the OWNER RIGHTS ACE, a Low client cannot open
   it for `WRITE_DAC`. A Low client can read a Medium server's token. This
   transport would use that descriptor through the per-address pipe factory
   of that RFC's 5.2, which is its phase 1 and not built. On main,
   `_install_pipe_factory` (`mcp_gateway/transport.py`) gives every pipe in
   the process one descriptor. The hand-out pipe would be a second pipe in
   the dashboard process, so it needs its own placement rule beside the agent
   pipe's (that RFC's 5.3). A peer check by process tree, and the reporter's
   own Windows build, still need a probe on a real host.
3. **Governed hosts.** Decided on 2026-12-22, see 5.5. The number is kept so
   the other points keep theirs.
4. **Override vs. the launcher's own rewrite.** Some Codex launchers rewrite
   `config.toml` on every start. Whether a `CODEX_CONFIG` entry for
   `aws.credential_export` wins over that file on the reporter's build has to
   be checked live.
5. **Which provider id.** The override names one provider, the id the owner
   types on the card (filled with `amazon-bedrock`).
6. **Seal the program's folder.** A maintainer may ask for more than 6.2's
   limit: the masked spawn would get the approved program's folder as a
   read-only path, the way the mask already seals other paths, so the child
   could not change that program at any tier (files the program loads from
   elsewhere stay as 6.2 states). **Decided: do not seal the folder.**
   A launcher that updates itself in place would break. Point 7's fingerprint
   narrows the same gap without breaking it: such a launcher asks again after
   each update instead. Neither covers the files the program loads from
   elsewhere (6.2), and a seal would cover only the program's own folder.
7. **Where the first yes is asked.** Today a confirm is recorded only when the
   hold in `aws_vend/hold.py` sees an `aws_access` tool call. The helper's
   request for this kind is not a tool call, and the export's identity is known
   only once the command has run, so nothing asks for this kind yet. **Decided:
   the owner card gives the first yes.** After the owner applies the
   card, the gateway runs the command once, outside the mask. The card then
   shows the account and role of that credential, which the gateway reads with
   STS `GetCallerIdentity`. The owner presses Allow there. That records a
   confirm for this kind and this identity only. It is kept apart from
   `aws_access` confirms, so a yes on one card never serves the other. There is
   no second place to give it, and nothing an agent can press. A changed
   command, or a run that returns another identity, asks again on the card. The
   owner can withdraw Allow on the same card. This first run starts only because
   the owner applied the card. It never starts on its own.

   **The yes outlives a restart.** Crew restarts with every update. A yes kept
   in memory would stop every Codex chat after each update, until the owner
   finds the card again. So the gateway stores the yes, tied to the exact
   command, its program files (below) and the account and role. Before it runs
   the command, the gateway compares the command in the owner setting with the
   stored one. It runs the command only when they match. On every run it then
   compares the identity the credential belongs to. Same command, same
   identity and the same files: it goes on, and nobody is asked. Any one
   changed: nothing is handed out and the card asks.

   **The yes is tied to the program file too.** The stored yes also holds the
   SHA-256 of the resolved program file, with links followed. It also holds the
   SHA-256 of each argument, or `--opt=value` value, that names an existing
   file. For `python3 x.py` that is `x.py` as well as `python3`, because `x.py`
   is what runs. The gateway takes these before the first run. It checks them
   before every run, and before every hand-out from the cache. One changed:
   nothing runs and no cached credential is handed out. The card then shows
   which file changed and its new hash, and nothing runs until the owner presses
   Allow for that new hash. Only after that Allow does the run that reads the
   identity take place. A child that rewrites the program file in `~/.local/bin`
   changes its hash, so the gateway does not run it. Files the program loads
   from elsewhere are not covered (6.2). The cost: a tool that updates itself in
   place asks again after each update. That is one Allow and no other prompt. It
   also makes Allow a routine click, so the card names the changed file plainly.

   A withdraw, a changed command or a changed program also drops the
   exporter's cached credential. If `GetCallerIdentity` fails, nothing is
   handed out, and the card says the identity could not be read.

   The closest store that exists is `aws_service_consent.json`
   (`aws_consent_path` in `config/loader_locations.py`). It holds the
   owner's consent to paid AWS services, one record per service, with the
   account and ARN that were confirmed. Only the gateway writes it, and a grant
   is added only through the owner-authenticated route `/api/aws/consent`
   (`aws_consent.py`, `record_grant`). There is no CLI verb. The sandbox mounts
   it read-only and hides it from a masked child (both lists in
   `sandbox_leaves.py`). It is on the secret floor that blocks agent tools
   (`_CREW_SECRET_LEAVES` in `security/paths_lists.py`). On Windows the data
   home is never labelled Low, so a Low child cannot write it.

   That file is not quite enough. The design rests on the child being unable to
   write the yes: a child that could would copy the true command and identity
   into it and skip Allow. On Linux the seal is a bind on the file itself, and
   the gateway saves by renaming a new file over it, which detaches that bind.
   6.2 states the same limit for `config.json`, but `config.json` has an
   endorsed copy and this file has none. `cron-store` avoids the limit by
   sealing a directory instead (its note in `sandbox_leaves.py`). So PR 1 would
   build a small store: one file in a new data-home directory. The sandbox seals
   that directory as a directory and hides it from the masked child. Only a
   route beside `/api/aws/consent`, with the same owner auth, writes it, and
   there is no CLI verb. It holds one record per command, account, role and the
   fingerprints, and the card's withdraw removes it.

   Why this differs from `aws_access`: there the agent asks for access at run
   time. A yes that ends with the gateway is a fair limit there. Here the owner
   typed the command, and the command itself is already kept across restarts.
   The yes belongs with it. Memory only would cost the user this: after every
   update, Codex chats fail until the owner opens the card and presses Allow
   again.

   This is a new approval, so it needed the maintainer's yes (`AGENTS.md`).
   Maintainer bolichen97 gave it on #62078 (section 7). Until PR 1 is built, the route
   stays refused for an identity nobody confirmed.

## 8. Alternatives rejected

- **Expose `~/.midway` to Codex.** The cookie signs in to every SSO-gated
  service; that is far wider reach than Bedrock credentials.
- **Run Codex unmasked on Windows (#50977).** Drops the control for every
  store, not only this one.
- **Put credentials in the spawn's environment.** No refresh during a long
  session, and `AWS_*` secret variables are scrubbed from agent spawns by
  policy (`_SENSITIVE_ENV_PREFIXES`).
- **Run the command named in Codex's `config.toml`, or fill the card from
  it.** That file is writable by the masked child, so the gateway would run a
  child-chosen program unmasked, or one owner click would approve it.
- **Only improve the failure text.** The user still cannot use Codex.

## 9. Plan

Already built: the export note of 5.4, in #59853. The rest waits until this
RFC is agreed.

1. PR 1: exporter, owner setting and card with its Allow (open point 7),
   listener kind, Codex override, the rest of the failure text, tests (POSIX).
   The tests cover three cases. A changed program or file argument runs
   nothing. A withdraw, a changed command or a changed program drops the
   cache. A failed `GetCallerIdentity` hands out nothing.
2. PR 2: Windows transport (open point 2), after a probe on a real host.
3. Governed hosts: the new policy scope, off by default, and the check for
   this kind next to `host_is_served` (5.5), in PR 1 unless the maintainer
   asks for its own PR.

PR 1 alone does not help the reporter, who is on Windows. The two PRs share
almost everything. Shared: the owner setting, the card and its Allow, the
exporter and its cache, and the new identity kind in `aws_vend/handout.py`.
The Codex override and the failure text are shared too. Only the transport is
per platform. On POSIX it is today's `AF_UNIX` listener and helper. On
Windows it is a new named pipe, the helper's client side, a peer check, and
`wiring.apply`, which today returns early when `os.name != "posix"`.

Windows cannot come first on its own. A pipe with no exporter behind it serves
nothing. Carrying today's `aws_access` kind over it would widen a different
feature. So PR 1 lands first, and PR 2 follows in the same release. One PR for
both is possible if the maintainer prefers it, but it is larger and its
Windows half waits on the probe. Until PR 2 lands, the card says plainly that
Windows is not served yet.

Real-machine verification: the reporter's case (Windows, cookie-based export)
reproduced on main and passing on the branch; plus one macOS run with an
expired export cache.
