---
title: Named Kiro sign-ins on the Kiro Agent route -- several held at once, one bound to each session
summary: "Nothing built on main. Answers [#4184](https://github.com/kirodotdev/KiroCrew/issues/4184), from the closed draft in [#24839](https://github.com/kirodotdev/KiroCrew/pull/24839); acceptance and un-parking requested from a maintainer. Verified at `6c2666442c`: `TokenStore` (`src/kiro_crew/auth/store.py`) is one vault at `<data_home>/kas`, and the engine's token callback reads `default_token_store()` (`src/kiro_crew/acp/kas_host_auth.py`) for every process."
status: draft
author: kyleseaman, with kirocrew-worker; from Premshay's draft in #24839
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 6c2666442c
doc-pr: 49486
implementation-prs: [49737]
tracking-issues: [4184]
supersedes: []
superseded-by: []
---

# RFC: Named Kiro sign-ins on the Kiro Agent route

Status: draft. Nothing is built. Acceptance is requested from a maintainer
([MAINTAINERS.md](../../MAINTAINERS.md)). The request,
[#4184](https://github.com/kirodotdev/KiroCrew/issues/4184), is labelled `parked`
and `needs-human`, so a maintainer must also un-park it
([GOVERNANCE.md](../../GOVERNANCE.md)) before any code PR starts.

Every code reference below was read at main
`6c2666442c0c5231decfc37eba05bd88faca487a` (2026-12-08). Paths are under
`src/kiro_crew/` unless they start with `website/`, `docs/` or `.github/`.

**Origin.** This RFC starts from Premshay's draft in
[#24839](https://github.com/kirodotdev/KiroCrew/pull/24839), as corrected on the
fork commit `36892159e01abd0a3eff7c67fb2fc27c8cdbc636`. That draft covered every
harness and a live account switch. This one keeps its core (an account per
session, a Crew-owned credential store per account, refuse rather than fall back)
and narrows it to the one route where Crew already owns the credential: the
built-in Kiro Agent (KAS) route, which runs without kiro-cli. It adds what the
draft left open on that route: process sharing, identity retirement, background
work, every reader of the token store, and the exits by which work can reach
another identity today. The second comment on #4184 (2026-12-07) states the
requirement this RFC is built to: billing attribution must be guaranteed, not
just convenient.

## Summary

An owner can hold several named Kiro sign-ins at once on the KAS route, for
example one for their company's work and one a client provides for that
client's work. Every session is bound to exactly one sign-in when it is created.
Its subagents, spawned runs, workflow steps, the sessions it creates and the
cron jobs it adds inherit that binding. Changing the default sign-in binds only
sessions created afterwards. A session whose sign-in expired or was removed is
refused and asks for that sign-in; it never runs on another one. The bound
sign-in is shown on the chat, the cron row and the subagent card. With no named
sign-ins configured, nothing changes.

## Motivation

### Current state (read at `6c2666442c`)

Each claim names the file and the symbol it was read from.

- **One vault, one identity.** `TokenStore` (`auth/store.py`) is one vault
  rooted at `Path(data_home) / "kas"`, one entry per identity kind
  (`_PRIORITY`). Its markers live beside it: `signed-in`
  (`signin_generation`), `signed-out`, the per-identity refresh locks and
  `signout.lock`. `SecretVault.__init__` (`secrets/vault.py`) takes the
  directory it is given, so a second store is a second directory, not a change
  to the vault.
- **Switch account replaces.** A device sign-in with `replaces` bumps the sign-in
  marker, saves the new token and deletes every other slot under the sign-out
  lock (`KasLoginService._save_token`, `auth/service.py`). `_login` in
  `cli_kas_login.py` prints "Run `kirocrew kas logout` first to switch
  accounts".
- **The engine asks the gateway for its token, per process.** On a process
  spawned with Crew as the auth owner, the engine sends
  `_kiro/auth/getAccessToken`. The reader loop (`acp/runtime_reader_loop.py`)
  answers it off-loop with only the message id and method, because the request
  "carries no sessionId". `KasHarness.answer_request` (`acp/harness/kas.py`)
  calls `answer_get_access_token`, whose vault path `answer_from_vault`
  (`acp/kas_host_auth.py`) reads `default_token_store()`. So one engine
  process gets one token, and the account is a property of the process.
- **The harness object is per process.** `harness_for`
  (`acp/harness/__init__.py`) builds a new harness on each call, and each
  `AcpRuntime` caches its own (`_harness_resolved`, `acp/runtime_class.py`).
  The KAS harness already keeps per-process auth facts on itself:
  `spawn_machine_auth` and `spawn_api_key_identity`.
- **The KAS route has several auth owners.** Only one of them is Crew's vault
  (`KasHarness.resolve_spawn` and `_bundle_spawn_plan`, `acp/harness/kas.py`):
  - Relay route with an empty vault: `vault_holds_identity_off_loop` answers
    false, the plan is cli-owned (`build_kas_argv(..., host_auth=...)`) and
    kiro-cli signs in from its own store.
  - Bundle route with `agent.kas_api_key_sign_in`, an empty vault and
    `KIRO_API_KEY` set: `api_key_sign_in_applies_off_loop` is true and the
    engine signs in with the key.
  - Machine mode, `agent.kas_auth: machine` with `agent.kas_token_path`
    (`kas_machine.configured_machine_auth`).
  - A workload-identity host and a pod whose own vault is empty asking its host
    (`answer_get_access_token`, `acp/kas_host_auth.py`).
  - A sign-in on an edition's own start URL refuses local agents on every route
    (`stored_sign_in_registered` in `resolve_spawn`), and the LTS build holds one
    sign-in under an account lock (`lts_sign_in.py`).
- **Per-process identity checks assume one live identity per gateway.**
  `_combine_identity_fingerprints(cli, crew_vault, api_key)`
  (`kiro_prerequisite_identity.py`) is the gateway's one fingerprint.
  `_retire_sessions_on_identity_change` (`dashboard/chat_turn/account_identity.py`)
  runs before every dashboard turn (`dashboard/chat_turn/turn_admission.py`)
  and, unattended, before every other acquire (`install_acquire_identity_check`).
  Each process is stamped with the account it loaded (`spawn_identity` in
  `agent_sdk/kas_model_catalog.py`; `read_spawn_identity` in
  `kiro_prerequisite_identity_tracking.py`), and a stamp that differs from the
  live fingerprint is flagged (`flag_identity_stamp_mismatches`,
  `session_lifecycle_parts/identity_retirement.py`). The sweep,
  `retire_kiro_identity_sessions` in the same file, retires every KAS and Kiro
  process.
- **Process sharing keys every spawn input, and the account era.**
  `ChatRuntimeKey` (`acp/chat_runtime_sharing.py`) lists every process-level
  input, including `spawn_identity`, "the ACCOUNT era this start read". A
  subagent may run on its parent's KAS process (`subagent_host_refusal`,
  `acp/kas_subagent_sharing.py`), a workflow step may run on its chat's process
  (`shared_host`, `workflows/shared_nodes.py`), and a warm-pool claim is keyed by
  agent alone (`_claim_from_pool`, `session_pool.py`).
- **A precedent for a per-session, per-process binding exists.** The AWS project
  profile is recorded on the session (`aws_project_profile`,
  `session_parts/record.py`) and compared against the parent before a subagent
  shares the parent's process (`_aws_profile_rules_out_sharing` in
  `subagent_manager/run_start.py`; `aws_profile_differs_from_parent` in
  `session_allocation_parts/companions.py`) and before a workflow step shares
  (`shared_host`). The session map stores KAS-only per-session state
  (`KAS_MEMORY_FIELD`, `session_map.py`), but it is not a trust anchor: sandboxed
  code can rewrite `session_map.json` (module docstring of
  `apps/app_slack_posts.py`).
- **Most session starts go through one factory.** `_acp` in
  `create_provider_factory` (`config/loader_config.py`) takes named per-session
  overrides that its catch-all never swallows (`backend_override`) and passes a
  per-session route pin (`harness_pin=route_pin(...)`). A few KAS processes are
  started without it (§6 lists them).
- **Crons name their creator, not an account.** `CronJob.session_key`
  (`cron_service/model.py`) is the session that created the job, `CronJob.model`
  is a per-job pin and `CronJob.env` a per-job environment. A cron run is its own
  session (`cron:<id>`, built in `cron_service/identity.py`), not a child of its
  creator.
- **Background work runs on one gateway-wide runtime.** `background_turn`
  (`llm_helpers_parts/background_turns.py`) takes the shared background session
  (`BACKGROUND_KEY`, `session_parts/policy.py`) for chat titles
  (`messaging/auto_title.py`), a session's history consolidation pass
  (`history_consolidation_pass.py`, `CONSOLIDATE_KEY`) and auto-skill detection
  (`history_consolidation_skills.py`). Knowledge extraction runs on that runtime
  or on a KAS process of its own (`PoolKasRuntime`, `knowledge/llm_pool_runtime.py`).
- **Failover can change identity.** `agent.acp_failover` reacts to `usage_limit`
  and `auth` (`RUNTIME_TRIGGERS`, `acp_failover.py`) and moves a subagent to
  another backend at spawn (`failover_successor`) or at run time
  (`take_runtime_hop`), both in `acp_failover_chain.py`.

### What happens today when the KAS sign-in changes

The second comment on #4184 asks this. Read from the code and
`docs/system-specs/modules/kas-auth.md`; not run on a live gateway. The same
answer is now in that spec and in the getting-started guide, from #49485 (merged).

1. **Switch account** saves the new sign-in, bumps the sign-in marker and deletes
   every other slot (`KasLoginService._save_token`). The vault holds one account.
2. Nothing is retired at that moment. The next dashboard turn runs the identity
   check (`_retire_sessions_on_identity_change`); a cron fire, task step or
   workflow step runs it unattended (`install_acquire_identity_check`). The sign-in marker is part of the
   fingerprint, so a switch reads as an account change (`kas-auth.md`,
   "Sign-in generation").
3. Idle Kiro-backed processes are retired; a busy one is marked
   `retire_on_identity_change` and evicted at its next turn boundary
   (`retire_kiro_identity_sessions`).
4. A retired chat keeps its transcript but loses its native conversation pointer
   (`SessionMap.clear_sid`, called by the sweep), so it continues on the NEW
   account at its next turn, without asking.
5. A turn already running keeps going. The engine caches its token and asks the
   callback again later, and the callback reads whatever the vault holds then.
   So a long turn can finish on the new account.
6. On a switch between two signed-in accounts, the chat path spares an idle
   parent with live `spawn_run` children (`spare_children` in
   `_retire_sessions_on_identity_change`); those children pick up the new account at
   their next callback. On Sign out the sweep retires parents and children, and
   the replacements "re-probe the vault and, finding nothing, spawn kiro-cli-owned"
   (`_retire_runtimes_after_sign_out`, `dashboard/handlers/kas_login.py`), which is kiro-cli's own account
   when kiro-cli is signed in.
7. A cron's next fire is checked at acquire, retires the job's session and starts
   on the new account.

So today a switch moves all running and future work to the new account within
one turn per session, with no prompt, and a turn or child already running can
span both accounts.

### Problems

1. Work for two subscriptions cannot run at the same time on one gateway.
2. Switching moves every session, including long-running ones, to the new
   account without asking.
3. Several paths can move a session's work to another identity with no refusal:
   the cli-owned fallback after sign-out, an API key in a cron job's `env`, a
   failover hop, a shared process, and helper work on the background runtime.
4. Nothing shows which account a session, cron or subagent is billed to.

## Goals

Each goal names the phase that delivers it and the exit criterion that proves it
(Migration plan).

- **G1.** Several named KAS sign-ins are held at once. (Phase 1)
- **G2.** Every session is bound to exactly one sign-in at creation. Subagents,
  spawned runs, workflow steps, sessions a session creates and the cron jobs it
  adds inherit the binding. Changing the default never moves a bound session. The
  binding survives a gateway restart and exists for sessions with no dashboard
  slot (messaging threads, bots, `kirocrew chat`). (Phase 2)
- **G3.** Fail closed: an expired or removed sign-in refuses and asks for that
  account. Every exit to another identity is refused (§4). (Phase 1 for the
  sign-in surfaces and the hosts that offer no named accounts, Phase 2 for every
  exit a running process can take)
- **G4.** The account is a property of the engine process, so process sharing,
  subagent hosting, warm-pool claims and workflow step sharing key on it. (Phase 2)
- **G5.** Identity retirement (fingerprint, spawn stamp, sweep, sign-out, sign-in
  refresher) works per account. (Phase 2)
- **G6.** Each kind of background and helper work has a stated account (§6).
  (Phase 2)
- **G7.** Every reader of the gateway-wide token store has a ruling (§7),
  including the credits and usage readout. (Phase 1 for the CLI readers,
  Phase 2 for the refresher and the process readers, Phase 3 for the sign-in
  routes and the dashboard readers)
- **G8.** With no named sign-ins configured, behaviour is byte-identical to today.
  (Every phase)
- **G9.** The bound account shows on session, cron and subagent views; Settings
  can add, remove and set the default. (Phase 3; the API fields in Phase 2)
- **G10.** Open PRs touching the same code are named with the rule each must
  follow (§10).

## Non-goals

- **Claude Code and Codex account homes**, and any harness other than KAS. Premshay's
  draft covers them; they need probes this RFC does not run.
- **Switching a running session's account in place.** A session keeps the account
  it was created with. To work on another account, start a new session.
- **Usage-limit failover** between accounts, or any automatic move between them.
- **A default account per project or workspace.** The second comment on #4184 lists
  it as nice to have. It fits on top of this design (a binding rule before "else
  the default"), and is left to a later RFC.
- **kiro-cli-owned sign-in.** kiro-cli's store cannot be moved per process on
  every platform, so named sign-ins exist only where Crew owns the credential.
- **Named API-key sign-ins.** The key would reach the child in its environment.
- **Remote and managed instances** (`cloud/login_target.py`,
  `managed_env/core_signin.py`) keep their one sign-in. A managed box runs in
  machine mode, which refuses named accounts; a named sign-in typed directly on
  a remote box is not detected in v1 (§1).

## Design

### 1. Accounts and their storage

```jsonc
"agent": {
  "kas_accounts": {
    "default": "system",                 // Phase 2; absent means "system"
    "labels": { "acme": "Acme (client)", "corp": "Company" }
  }
}
```

- The key follows the existing flat `agent.kas_*` settings (`kas_auth`,
  `kas_bundle`, `kas_token_path`, `kas_api_key_sign_in` in
  `config/sections_agent.py`).
- **`system` is reserved.** It is today's vault at `<data_home>/kas`, with today's
  auth owners, and always exists. Nothing migrates.
- **Named ids** match `[a-z0-9-]{1,32}`. An account exists when it has a label;
  labels are at most 64 characters and are display text only.
- **Vault.** A named account's store is `TokenStore(data_home, account=id)`, rooted
  at `<data_home>/kas/accounts/<id>`, with its own `.vault` (own key file), its own
  `signed-in` and `signed-out` markers and its own refresh locks. Encryption,
  locking and refresh are unchanged. The id becomes a path component, so the
  `TokenStore` constructor itself validates it (the id rule above, and `system`
  is not a named id), not only the CLI and the routes. `TokenStore._assert_unlinked`
  (`auth/store.py`) checks every level, `kas`, `kas/accounts`,
  `kas/accounts/<id>` and its `.vault`, as it checks `kas` and `kas/.vault` today,
  and each level is created through `make_owner_only_dir`
  (`platform_owner_compat.py`), because `SecretVault` creates missing parents with
  the default permissions. `kas/accounts` does not collide with `kas/mcp-grants`
  (`GRANT_STORE_PARTS`, `mcp_grant_kas.py`).
- **Sign-in flows.** Today the dashboard holds one `KasLoginService` over the
  default store (`kas_login_service` on the app, `dashboard/handlers/kas_login.py`),
  its pending flows are keyed by login id, and gateway shutdown closes that one
  service (`dashboard/server_runtime/service_hooks.py`). From Phase 3, when the routes take an account, there
  is one service (or one store per pending flow) for each account; poll and
  cancel take the account and refuse a login id that belongs to another one, so a
  flow begun for A cannot complete into B; shutdown closes every account's
  service.
- **Removal.** Removing an account deletes its label and its vault directory,
  under the same per-account lock a sign-in save takes, and cancels any sign-in
  pending for that id. A sign-in save rechecks under the lock that the id still
  has a label and stores nothing when it does not, so a removed account cannot
  come back through a sign-in that was already in flight.
  Removing the account that is the default resets the default to `system`.
  Sessions and crons bound to the removed account keep their records and refuse
  (§4).
- **An id is pinned to an identity, not only a name.** Each named binding record
  also stores a digest of the sign-in the session was created under, over the
  claims of `_VAULT_IDENTITY_CLAIMS` (`auth/bridge.py`) that name the account
  (`identity`, `provider`, `profile_arn`, `region`), leaving out `client_id`,
  `token_endpoint` and `auth_method`, which a re-registration of the sign-in
  client can change, and the sign-in marker, so a re-sign-in to the same identity
  changes nothing. A spawn whose account now
  holds different claims is refused with a card, and the owner accepts the new
  identity per session, as for `system` (§4). Because two sign-ins of one kind
  can share every claim (`kas-auth.md`, "Sign-in generation"), signing in to an
  id that has bound sessions or crons also asks the owner, at sign-in, to
  confirm that those sessions will run on the new sign-in, naming how many there
  are; declining writes a refused mark on each of those records, so they stay
  refused even though the digest cannot tell the two sign-ins apart. The confirmation, the save of the new
  sign-in and every new binding to that id take one per-account lock; the save
  rechecks the count under it and asks again if it changed, so no binding made
  meanwhile moves unconfirmed.
- **Owner-only.** Config is not writable by agents. Adding, labelling, removing an
  account and setting the default are owner actions (CLI on the host, or the
  dashboard routes behind `_require_machine_owner`,
  `dashboard/handlers/kas_login.py`). No MCP tool and no change card can
  touch `agent.kas_accounts`.
- **Where named accounts are not offered.** They are refused, not offered, on a
  gateway in machine mode, on a workload-identity host, in a pod borrowing its
  host's sign-in, on an edition start URL, on the LTS build, and on a managed
  box, which runs in machine mode (the gateway that provisions managed boxes,
  `lane_enabled` in `managed_env/settings.py`, is not one). Those hosts have one identity
  by design. A remote instance is different: it has no marker in its own
  gateway. The launching machine drives its sign-in with `kirocrew kas
  login|whoami|logout` and no account (`cloud/login.py`) and reads the `system`
  store (`local_vault_identity`, `lapsed_local_vault_sign_in` in
  `cloud/login_target.py`), so that path stays `system`-only; a named sign-in
  typed directly on a remote box is not detected in v1 (open question 3).

### 2. Binding a session at creation

The binding is a per-session value, `kas_account`, decided once when the session
is created and never re-resolved.

| Session source | Bound to |
|---|---|
| `kirocrew chat` and `kirocrew chat --headless` | `--account <id>`, else the default. Terminal chats share one session key today (`_CLI_SESSION_KEY`, `cli_chat.py`), so while `agent.kas_accounts` is configured every new terminal chat gets a durable key of its own, `cli_chat:<id>`, used by the provider, the tool gate's caller and the audit rows. Code that recognises a terminal chat by the exact key `cli_chat` (`_infer_source` in `sel.py`, which governance profiles use to pick the `cli` surface; `context_assembly/sections.py`; `messaging/link.py`) matches the `cli_chat:` prefix too, as `validation_parts/input_bounds.py` already does, so the CLI governance profile keeps applying. The association of the chat's native session id with that key and its account is kept in the binding store (below), not trusted from the agent-writable run record (`cli_chat_runs.py`); `--continue` and `--resume` look the key up there by session id and refuse a run record that disagrees. A terminal chat started before named accounts keeps `cli_chat`, whose backfilled record is `system`. Without `agent.kas_accounts` the key stays `cli_chat` |
| Dashboard new chat from the machine owner (`is_host_owner_dashboard_request`, the check behind `_require_machine_owner`) | the account in the create request, else the default |
| Dashboard new chat from any other caller with dashboard access | the default; a `kas_account` in the request is refused |
| A chat created through `POST /api/chat/slots` by a script cron (`cron_creator_admission`, `dashboard/handlers/_shared_route_guards.py`) | the job's stamp; a differing `kas_account` in the request is refused |
| A chat created by an app (app-token caller, `dashboard/chat_api/slot_create.py`) | the default; a `kas_account` in the request is refused |
| Side chat (`side:<slot>`, `dashboard/handlers/side.py`), reply thread (`thread:<slot>:<id>`, `dashboard/chat_threads.py`) and any other key derived from a slot's key | the parent slot's binding |
| Prompt optimizer (`_optimizer`, `dashboard/handlers/optimizer.py`) | the request gains a slot id (it carries none today); the gateway checks the slot and uses its binding, one optimizer session per account. The slot id passes the same access check the chat routes apply. A draft for a chat not created yet binds to the account the machine owner's new-chat picker shows, and to the default for any other caller; any other request with no slot id is refused while a named account exists |
| A task run (`task_run`) | the creating session's binding; a task run started from the dashboard with no originating session binds to the default |
| A session installed by session transfer (`dashboard/session_transfer_install.py`), an owner action | the account the owner picks in the install, else the default; an account named inside a transferred bundle is never read |
| Messaging threads and bots (Slack, Discord, Telegram and the other channels) | the default at the moment the thread's session is created |
| Subagent (`spawn_run`), `spawn_continue` | the parent's binding, read from the parent's binding record, so it holds after the parent ended |
| Workflow step (`acquire_step_session`), workflow planning from an intent (`decompose`, `task_planner.py`, through `SessionManager.open_task_session`) | the originating session's binding, carried on the run and on its `:decompose` session |
| A session created by a session (`session_create`, work dispatch) | the creator's binding |
| Cron job | stamped on the job when it is added: the creating session's binding, or for a job added from the dashboard or CLI the account named in the request, else the default. Each run's session (`cron:<id>...`) reads the job's stamp |
| Reset successor, compaction restart, reload | same session key, same record, same binding |

- **Every other source.** About 60 lines in some 35 modules call a session
  manager's `get_or_create` at `6c2666442c` (the exact count depends on whether
  docstrings and private helpers are counted); the table names the sources a user starts. The rest
  follow three rules, and Phase 2 holds a test-kept list of every call site with
  its rule, so a caller added later without one fails the test:
  - a restart, reload, compaction, park or stop of an existing key
    (`session_compaction.py`, `session_lifecycle_parts/`, `session_parts/`)
    keeps that key's record;
  - a key derived from another session (`side:`, `thread:`, `subagent:`,
    workflow steps, `taskrunner:refine:<ms>` from `dashboard/handlers/taskrunner.py`
    when it refines a run that has an originating session) inherits that
    session's record;
  - a key with no session behind it (a webhook agent run, `hook:default:<id>`
    in `dashboard/handlers/hooks.py`; the heartbeat, `_hb`; app sessions in
    `apps/agent_turn_sdk.py`) binds to the default when it is created. The
    decision model is a derived key: it runs for the session it evaluates
    (§6), so its runner gains that session's key, which its `Runner` contract
    does not carry today.
- **Where the binding lives.** Not in the session map: `session_map.json` is a
  file sandboxed code can rewrite (the module docstring of
  `apps/app_slack_posts.py` says so and keeps its own authority elsewhere for
  that reason), so a binding read from it could be forged by the agent it
  governs. The authoritative record is a gateway-only store,
  `<data_home>/kas/bindings/`, one record per session key, inside the directory
  all three masks already hide (see Sensitive Change Review), written through
  the same link-refusing, owner-only directory helpers `TokenStore` uses. Agents
  can neither read nor write it.
- **Writing it.** The gateway, or for a terminal chat the owner's own CLI process
  on the host, writes the record when the session is created by one of the
  sources in the table, before anything is spawned for it; a write
  that fails refuses the spawn. No agent-supplied value is ever written: a
  session an agent creates gets its creator's record. `CronJob` gains
  `kas_account` beside `model` (`CronJob.model`, `cron_service/model.py`), set in
  `add_job` (`cron_service/service/job_writes.py`). Every key derived from a job
  (`cron:<job id>`, a stateless run's `cron:<job id>:<run id>`, `_STATELESS_RUN_KEY`,
  and a sequence step's `cron:<job id>:<agent>`, both in
  `cron_service/identity.py`) gets a record that copies the job's account, identity
  digest, `system` route pin and refused mark, so a run cannot re-pin a `system`
  job to another route after a sign-out; `crons.json` sits in
  `cron-store`, which the file-tool fence and the OS sandbox already seal
  (`_CREW_SECRET_LEAVES`; `_CREW_READONLY_LEAVES` in `sandbox_leaves.py`), so the stamp is not
  agent-writable either. The session map and the slot metadata
  (`dashboard/slot_persistence/metadata_codec.py`) may carry a copy for display;
  nothing reads a binding back from them.
- **Reading it.** `_acp` (`config/loader_config.py`) gains a named
  `kas_account` kwarg, never absorbed by its catch-all, passed by each caller in
  the table and carried to the KAS harness on `SpawnContext`. `_acp` reads the
  record; a caller's value that differs from an existing record is refused, and
  is written only for a key that has no record yet.
- **Record names and retention.** A record's file name is a digest of the session
  key (keys contain `:`, which is not a plain file name on Windows). A record is
  removed when its session is deleted; a cron job's record goes with the job.
- **Sessions from before named accounts.** A key with no record is bound to
  `system`. The backfill is an idempotent sweep that runs on state, not on one
  route: at gateway start and on each config load, while `agent.kas_accounts`
  names an account (however the label got there: the CLI, Settings,
  `kirocrew config set` or a hand edit), the gateway writes a `system` record,
  with its route and that route's pinned component (§4), for every session key
  it knows (session-map rows, slots, cron jobs) that has no record yet. A session
  that existed before cannot later read as new and bind to a changed default;
  until the first sweep has run, no session binds to a named account. A creating
  path writes its record, with an exclusive create, before the key appears in
  the session map, a slot or a cron job, so the sweep never sees a key that is
  still being created; the sweep also creates exclusively, so it never replaces
  a record. That holds across the gateway and the owner's CLI process. A key with
  no record that a source in the table creates afterwards gets its record at
  creation.
- **Only KAS.** A named binding means "this session runs on KAS as account X". A
  session bound to a named account refuses a switch to another backend, and a
  spawn from it that names another backend (`spawn_run(backend=...)`, a crewmate
  pin) is refused, because that backend has its own identity.
- **The default** (`agent.kas_accounts.default`) is read only when a new session
  is bound. Changing it moves nothing that is already bound.

### 3. The account is a property of the engine process

- **Harness.** `KasHarness.resolve_spawn` records `spawn_account` from
  `SpawnContext`, as it records `spawn_machine_auth` today.
  `answer_request` passes it to `answer_get_access_token(account=...)`, which
  reads that account's `TokenStore`. `vault_holds_identity`,
  `api_key_sign_in_applies` and the route choice (`resolve_kas_route`,
  `relay_can_run` and `crew_sign_in_lapsed` in `acp/kas_route.py`) take the
  account too.
- **Process key.** `ChatRuntimeKey` gains `kas_account`, documented like its other
  fields: one process holds one account's token, so two accounts are two keys.
  `spawn_identity` is read from that account's vault.
- **Subagent host.** `subagent_host_refusal` adds "the parent's KAS process runs on
  another account". Inheritance makes the two equal; the check keeps a mismatch
  from ever sharing.
- **Warm pool.** A pooled process has no session key, so it is spawned for the
  default account and records it. `_claim_from_pool` is keyed by
  `(agent, kas_account)`; a mismatch cold-starts. A default change drains the pool
  as `_claimed_under_previous_identity` (`session_pool.py`) does.
- **Workflow steps.** `shared_host` refuses when the step's account differs from
  the host process's, next to the AWS profile check (`workflows/shared_nodes.py`).
- **Model catalog.** `kas_model_catalog` (`agent_sdk/kas_model_catalog.py`) holds
  one recorded catalog and one hidden-model list, each tagged with one identity
  (`_recorded`, `_recorded_identity`, `_recorded_hidden`,
  `_recorded_hidden_identity`), so account B's catalog replaces A's. Both become
  maps keyed by account, and each reader (`recorded_catalog_snapshot` and the
  picker) asks for the session's account.

### 4. Fail closed: every exit to another identity

A session bound to a named account spawns only with Crew as the auth owner
(`host_auth=True`) and reads only its own vault. Each exit below is refused for
it.

`system` keeps today's behaviour for each only while no session can bind to a
named account. From Phase 2, once a named account is configured, `system` is one
account among several and fails closed too: its binding record also stores the route it was created on (Crew-owned,
cli-owned or API key) and that route's own component of the `system`
fingerprint (the vault component for a Crew-owned spawn, the kiro-cli store or
the key component only when that is the route), never the whole combined value.
A spawn for a `system`-bound session whose route changed, or whose pinned
component changed, is refused with a card naming the change (a Switch account,
a sign-out, the cli-owned or API-key fallback taking over). The comparison
follows the rule of `identity_stamp_mismatch` (`kiro_prerequisite_spawn_identity.py`):
only two nonempty readings that differ are a change, a lost component is no
evidence, and an empty or partial reading is never stored as the pin. A route
that yields no definitive nonempty component (for example a kiro-cli-owned
sign-in whose store gives no identity fingerprint) cannot be pinned, so while a
named account exists a `system` session is not created on it, and a spawn of an
existing `system`-bound session onto it is refused with the same card. The
`system` pin takes the vault component as named pins take theirs (§1: the
account claims, without the client registration or the sign-in marker), so
re-signing in to the same identity refuses nothing, and a `system` sign-in or
Switch account while `system`-bound sessions exist asks the owner first, as a
sign-in to a named id does. That
function leaves the API-key component out, so an API-key-route pin compares the
stable key component of the gateway fingerprint, `_api_key_identity_claim`
(`kiro_prerequisite_identity.py`, an unsalted `_claim_digest`): a rotated key
refuses the session, and a restart with the same key does not.
`api_key_identity` (`agent_sdk/engine_sign_in.py`) is not usable for a persisted
pin, because its digest is salted per process (`_PROCESS_SALT`). The
owner can accept the new `system` identity for that session from the card, which
rewrites its record; nothing moves without that choice.

| Exit today | Where | Refusal for a named binding |
|---|---|---|
| Relay spawns cli-owned when the vault is empty | `KasHarness.resolve_spawn` | Never planned cli-owned. An empty or signed-out vault refuses before spawn with "Sign in to <label>" and `kirocrew kas login --account <id>` |
| Bundle signs in with `KIRO_API_KEY` under `agent.kas_api_key_sign_in` | `KasHarness._bundle_spawn_plan` | The key exception never applies; `KasHarness.apply_spawn_env` strips the key (`strip_kiro_cli_api_key`, `config/loader_credentials.py`) |
| A cron job's `env` sets `KIRO_API_KEY` | `CronJob.env`; named in `_retire_sessions_on_identity_change` | `add_job` and job updates refuse that key on a job bound to a named account, and the spawn strips it whatever its source |
| Machine mode, workload identity, pod host, edition start URL, LTS | `KasHarness.resolve_spawn`; `answer_get_access_token`; `lts_sign_in.py` | Named accounts are not offered there (§1); a bound session on such a host refuses to spawn |
| Sign-out replacements spawn kiro-cli-owned | `_retire_runtimes_after_sign_out` | Sign-out of a named account retires only its processes; their next turn refuses and asks for that account |
| Switch account deletes the other slots | `KasLoginService._save_token` | Acts inside one account's vault only |
| Failover hop to another backend on `auth` or `usage_limit` | `RUNTIME_TRIGGERS`; `failover_successor`; `take_runtime_hop` | While a named account is configured, no hop for any bound session, `system`-bound included, at spawn or at run time; the run ends with the account's own error |
| A session joins a process of another account | `ChatRuntimeKey`; `subagent_host_refusal`; `_claim_from_pool`; `shared_host` | Keyed on the account (§3) |
| The token callback reads the default vault | `answer_from_vault`; `vault_sign_in_refused` | Reads the process's account (§3) |
| Helper work on the background runtime | `background_turn` | Runs on the session's account (§6) |
| Remote work dispatch places a worker on a peer gateway, which runs on its own sign-in | `work_ledger.remote_dispatch`; `remote_dispatch_mailbox.py`; `dashboard/chat_api/slot_create.py` | A session bound to a named account, or a `system`-bound one while named accounts exist, places workers locally only; a remote placement is refused |
| A child or cron created from the session | `subagent_manager/run_start.py`; `acquire_step_session`; `add_job` | Inherits the binding (§2) |

**Expired or removed.** A refresh the issuer rejects, a vault with no usable
entry, or an account whose label was removed refuses the turn before anything is
spawned. The dashboard shows a card naming the account with its sign-in action;
an unattended run (cron, task step) fails with the same text and the usual
failure notice. Nothing retries under another account.

### 5. Identity retirement per account

- **Fingerprint.** The live fingerprint becomes a value per account. `system`
  keeps `_combine_identity_fingerprints(cli, crew_vault, api_key)` byte for byte.
  A named account's fingerprint is its own vault's fingerprint with its own
  sign-in marker, since its processes are always Crew-owned. While a named
  account is configured, each `system` binding record also keeps the `system`
  route and route component it was created under, and a change refuses instead
  of retiring and respawning on the new identity (§4).
- **Spawn stamp.** `spawn_identity(harness)` reads the harness's account;
  `read_spawn_identity` and `identity_stamp_mismatch` compare a process's stamp
  with the live fingerprint of the same account, so a process bound to account B
  is not flagged against the default.
- **Sweep.** `retire_kiro_identity_sessions` takes the account whose fingerprint
  changed and retires only that account's processes. The pre-turn check and the
  acquire check compare the session's own account.
- **Sign-out.** `POST /api/kas-login/logout` and `kirocrew kas logout` take an
  account and retire only its processes (`_retire_runtimes_after_sign_out`).
- **Sign-in refresher.** From Phase 2 it watches each configured account's vault file; today the
  path is fixed at `kas/.vault/secrets.enc` (`_vault_file`, `dashboard/sign_in_refresher.py`).
- **Profile choice.** An Identity Center profile pick (`kas-auth.md`, profile
  change) applies to the account whose sign-in it is.

### 6. Background and helper work

Two entry points reach the background runtime: `background_turn` and
`run_bg_oneliner` (both in `llm_helpers_parts/background_turns.py`), the second
through `get_bg_session` (`session_parts/runtimes.py`,
`session_background.py`). The rule: work whose prompt carries one session's text
or context runs on that session's account; work with no session behind it runs
on the default. Every caller at `6c2666442c`:

| Caller | Account |
|---|---|
| Chat and thread titles (`messaging/auto_title.py`; `_generate_title_via_kiro`, `_generate_refreshed_title` in `dashboard/chat_title.py`) | the session's |
| Session summary (`_flush_if_current` in `dashboard/chat_summary.py`; `_derive_rows` in `dashboard/handlers/sessions_parts/summaries.py`) | the summarized session's |
| Topic tags (`_maybe_topic_tags`, `dashboard/chat_auto_tag.py`) | the session's |
| Folder suggestion for a chat (`_pick_via_llm`, `dashboard/chat_folder_suggest.py`) | the chat's |
| Merge-back draft (`api_chat_slot_merge_back_draft`, `dashboard/chat_merge_back.py`) | the chat's |
| Link summaries (`_resolve_link_summaries`, `dashboard/chat_nav.py`) | each linked session's |
| Error canary after a failed turn (`_on_acp_error_card`, `dashboard/chat_turn/turn_failures.py`) | the failing session's |
| Dictation polish and endpointing (`api_stt_polish`, `dashboard/handlers/core_stt_speech.py`; `_classify`, `dashboard/stt_stream.py`) | the chat being dictated into; the default when there is none |
| Cron lesson contradiction check (`_classify_contradiction`, `dashboard/handlers/cron_lesson_supersede.py`) | the job's |
| History consolidation pass (`history_consolidation_pass.py`, `CONSOLIDATE_KEY`) | the session's |
| Auto-skill detection (`history_consolidation_skills.py`) | the consolidated session's |
| Workflow planning from an intent (`decompose`, `task_planner.py`, which opens its session through `SessionManager.open_task_session`) | the originating session's, carried on the run and on its `:decompose` session |
| Dynamic dashboard cards (`_generate`, `dashboard/card_lifecycle.py`), which read the slot's recent messages | the slot's |
| Folder icons (`generate_emoji_for_name`, `dashboard/chat_folders_icons.py`) | the default |
| Decision model (`build_session_runner`, `decisions/impl_llm.py`), which reads the evaluated session's transcript tail or tool call | the evaluated session's |
| Code-channel routing of an incoming message (`classify`, `slack/code_channels/classifier.py`) | the default: no session exists yet |
| Suggestions (`_build_context`, `suggestions.py`), which read recent sessions and the shared memory history | the default, reading only sessions bound to the default; the shared memory it reads is the second exception in Security considerations |
| Tips (`_build_context`, `tips.py`), which read the shared memory history | the default; same exception |
| Model cold probe (`_probe`, `dashboard/handlers/models_cold_probe.py`) and released-session sweep (`sweep`, `released_sessions.py`), direct `get_bg_session` callers that send no session text | the default |
| Knowledge extraction (`knowledge/llm_pool_session.py`; `PoolKasRuntime`, `knowledge/llm_pool_runtime.py`) | the default: its input is the knowledge base |
| MCP connection sign-in on a KAS engine (`_start_process`, `connections/mint_kas.py`) | the default, resolved when the process starts and passed to it; no fallback |
| Engine-side session titles | none: already off (`KIRO_DISABLE_SESSION_TITLE_LLM` in `KasHarness.apply_spawn_env`) |

`background_turn`, `run_bg_oneliner` and `get_bg_session` take the account, and
a caller that has a session passes that session's binding.

Not every KAS process starts through `_acp`. The ones that construct a runtime
directly are the provider start (`providers/acp_runtime_start.py`, reached from
`_acp`), the background runtime (`session_background.py`), the knowledge pool
(`new_runtime` in `agent_sdk/drivers/acp.py`, called from
`knowledge/llm_pool_runtime.py`), the connection sign-in (`_start_process`
in `connections/mint_kas.py`) and the warm connection mint (`_ensure_locked` in
`connections/warm.py`), both through their runtime factory, and a subagent's
companion runtime (`get_subagent_runtime` in
`session_allocation_parts/companions.py`, whose `_collect_parent_runtime_kwargs`
mirrors the parent's spawn inputs and gains the parent's account). Each passes an
account on `SpawnContext`, by the rulings above. From Phase 2, while a named
account exists, a KAS spawn whose context names no account is refused rather
than read as `system`, so a constructor added later without a ruling fails closed. The background runtime
becomes one per account in use: a named account's background process is spawned
when first needed and parked like today's (`BackgroundSessionRuntime`,
`session_background.py`). A default change displaces the default's background
process as a backend switch does (`BackgroundSessionRuntime._draining_bg_runtimes`).
The other long-lived helper processes do the same: the knowledge pool's
`PoolKasRuntime` and the warm connection mint's runtime (`connections/warm.py`)
record the account they were spawned for, and the next session on one whose
account is no longer the default parks it and spawns on the current default.
A new caller of either entry point must name its account; Phase 2 adds a test
that lists the callers, so one added later without a ruling fails. The user docs
say which work runs on the default.


### 7. Every reader of the gateway-wide token store

`default_token_store()` (`auth/bridge.py`) and direct `TokenStore(...)`
constructions, with a ruling each. "Per account" means the caller passes the
account it serves; `system` means unchanged.

| Caller | What it does | Ruling |
|---|---|---|
| `acp/kas_host_auth.py` `answer_from_vault` | engine token callback | per account (the process's) |
| `acp/kas_host_auth.py` `vault_sign_in_refused` | is a sign-in refusal real | per account |
| `acp/kas_host_auth.py` `answer_get_access_token`, its workload-identity and pod-host branches | answers before the vault, or asks a pod's host when the local vault is empty | `system` only; for a named account both refuse, with no fallback, on every callback, token refreshes included |
| `stored_sign_in_registered` (`auth/login/endpoints.py`) as read by `KasHarness.resolve_spawn` | refuses a sign-in on an edition's own start URL | per account (the process's), so a named account signed in on such a URL is refused too |
| `stored_sign_in_registered` as read by `kas_machine.py`, `dashboard/handlers/pod_host_sign_in.py` and `dashboard/kiro_readiness.py` | machine-mode, pod-host and readiness checks of the edition sign-in | `system` for the machine-mode and pod-host reads (those hosts offer no named accounts); per account for the readiness verdict, which serves the session's account from Phase 2 |
| `sign_in_refused` as called in `acp/runtime_session_load.py` | decides that a governance refusal is a sign-in problem | per account (the process's) |
| `api_pod_host_sign_in_token`, `api_pod_host_sign_in_refused` (`dashboard/handlers/pod_host_sign_in.py`) | a host answering a pod from its own vault | `system` |
| `vault_owns_sign_in` (`auth/whoami.py`), which reads the route config and whether the `system` vault holds an identity | whether this host runs the bundle route, so Crew's vault owns the sign-in | `system`; a named account is always Crew-owned |
| `auth/bridge.py` (`vault_holds_identity`, `api_key_sign_in_applies`, `api_key_waits_on_sign_out`, `vault_identity_fingerprint`, `vault_identity_claims`, `describe_vault_identity`) | route and identity reads | take an `account` argument, default `system` |
| `engine_sign_in` (`agent_sdk/engine_sign_in.py`), `vault_identity` and `spawn_identity` (`agent_sdk/kas_model_catalog.py`) | engine sign-in kind, catalog identity | per account |
| `resolve_kas_route`, `relay_can_run`, `crew_sign_in_lapsed` (`acp/kas_route.py`) | relay or bundle choice | per account |
| `_whoami`, `_logout`, `_login` (`cli_kas_login.py`) | `kirocrew kas whoami`, `logout`, `login` | per account (`--account`, default `system`) |
| `dashboard/handlers/kas_login.py` `KasLoginService(TokenStore(...))` | dashboard sign-in routes | per account (request field, default `system`) |
| `refresh_once` (`dashboard/sign_in_refresher.py`) | background refresh | every configured account |
| `vault_identity_sync` (`dashboard/handlers/kiro_vault_identity.py`) | signed-in identity for the account card | per account |
| `dashboard/handlers/sessions_parts/usage_refresh.py` (`_vault_write_stamp`, `_refresh_from_vault`) | credits pill and usage reading | per account: the header pill shows the default account; a chat bound to another account shows its own account's reading; readings are cached per account fingerprint |
| `kas_crew_signin_ready` (`dashboard/kiro_readiness.py`) | turn readiness verdict | per account (the session's) |
| `_crew_vault_holds_no_identity` (`kiro_prerequisite_identity.py`) | "nobody is signed in" | per account |
| `_default_provider` (`apps/kiro_calls.py`) | Kiro calls an app makes as the person | the default, read at call time; app grants are gateway-wide |
| `_bearer` (`dashboard/handlers/relay_viewer.py`) | gateway-level relay credential | `system` |
| `_default_provider`, `stored_sign_in_can_host` (`relay_client/lease_signin.py`) | gateway-level lease credential | `system` |
| `local_vault_identity`, `lapsed_local_vault_sign_in` (`cloud/login_target.py`) | identity a remote instance inherits | `system` |
| `vault_credential` (`managed_env/core_signin.py`) | managed lane's one sign-in | `system` |
| `_vault_entry`, `_vault_rejected`, `_vault_token`, `sign_in_command` (`lts_sign_in.py`) | LTS one sign-in | `system` (LTS offers no named accounts) |
| `seed_model_identity`, `require_model_identity` (`apps/builtins/aws_control/crew/runtime/container/supervisor/backend.py`) | a container's own data home | `system`, unchanged |
| `_doctor_agent_auth` (`doctor_checks/agents.py`), `kas_relay_entry` (`doctor_checks/services.py`), `cli_doctor_parts/kas_relay.py` | `kirocrew doctor` | `system`, plus one line per named account |

`connections/crew_oauth.py` defines its own, unrelated `TokenStore` class for MCP
connections, and the KAS MCP grant vault
(`kas/mcp-grants`) holds MCP server sign-ins. Neither is a Kiro identity; both
are unchanged.

### 8. Surfaces

- **CLI.** `kirocrew kas login --account <id> [--label <text>]`,
  `kirocrew kas whoami --account <id>`, `kirocrew kas logout --account <id>`;
  without `--account` each acts on `system` as today.
  `kirocrew kas accounts list|default <id>|remove <id>`.
  `kirocrew chat --account <id>`.
- **API.** From Phase 3 the `/api/kas-login/*` routes take an optional `account` (default
  `system`). `GET /api/kas-accounts` returns ids, labels, signed-in state and
  the default, never a token or e-mail. `PUT /api/kas-accounts/default` and
  `DELETE /api/kas-accounts/{id}` are owner-only. The chat create request takes
  `kas_account` from the owner only; for other callers §2 decides. Session rows, cron job rows and subagent run rows carry
  `kas_account`.
- **Dashboard.** Settings > Kiro account (`website/src/pages/developer/KiroAccountPanel.tsx`,
  `KiroSignInCard.tsx`) lists the accounts with add, sign in, sign out, remove and
  set default. The new-chat picker offers an account select when a named account
  exists. The chat header (`website/src/pages/chat/ChatHeaderMenu.tsx`), each cron
  row (`website/src/components/CronRowActions.tsx` and its list) and each subagent
  card (`website/src/pages/chat/SubagentRunCard.tsx`) show the bound account's
  label when a named account exists. The usage readout
  (`website/src/shell/topbar/kiroUsageReadout.tsx`) names the account it reads.
- **Audit.** Every account add, remove, sign-in, sign-out, default change and
  refusal writes a SEL row with the account id, never a label or token.

### 9. Backward compatibility: nothing changes without named accounts

With `agent.kas_accounts` absent: no binding record is written, no
`kas_account` field is written to any session-map row, cron job or slot
metadata, and terminal chats keep the `cli_chat` key; `ChatRuntimeKey.kas_account` is `""`
on every key, so placement is unchanged; the spawn argv and environment, the
fingerprint, the spawn stamp, the warm-pool key, the background runtime and every
CLI output are byte-identical to the base. Each phase carries a golden test of
these against the base commit.

### 10. Open PRs that touch the same code

Read 2026-12-08 with `gh pr view`. Each must follow the rule named when it or
the phase that meets it lands second.

| PR | Touches | Rule |
|---|---|---|
| [#29167](https://github.com/kirodotdev/KiroCrew/pull/29167) profile selector (Skripd) | `auth/service.py`, `dashboard/handlers/kas_login.py`, `auth/whoami.py` | the profile pick is per account |
| [#44432](https://github.com/kirodotdev/KiroCrew/pull/44432) credit-sharing account's own credits (kyleseaman) | `dashboard/handlers/kiro_usage_api.py`, `dashboard/handlers/sessions.py` | readings keyed per account (§7) |
| [#45212](https://github.com/kirodotdev/KiroCrew/pull/45212) GovCloud profile lookup (mbriones98) | `auth/login/control_plane.py`, `kiro_usage_api.py` | the lookup takes the account's token |
| [#49288](https://github.com/kirodotdev/KiroCrew/pull/49288), [#49289](https://github.com/kirodotdev/KiroCrew/pull/49289) kiro-cli store reads (patrigao) | `lts_sign_in.py`, `dashboard/handlers/sessions.py` | kiro-cli's store stays `system` only |
| [#45234](https://github.com/kirodotdev/KiroCrew/pull/45234) pace every Kiro prompt on the per-user request limit (Pearcekieser) | `acp/request_limit_gate.py` and the turn path | the pacer is keyed per account: two accounts are two request limits |
| [#46576](https://github.com/kirodotdev/KiroCrew/pull/46576) model-gateway key in Settings (jguoamz) | `acp/runtime_reader_loop.py`, `acp/kas_gateway_key.py` | a key is set per process, so it is stored per account |
| [#45944](https://github.com/kirodotdev/KiroCrew/pull/45944) hide the sign-in prompt under API-key sign-in (ashishdhillon) | `acp/kas_route.py`, `KiroSignInPrompt.tsx` | the prompt names the session's account; API-key sign-in stays `system` only |
| [#43309](https://github.com/kirodotdev/KiroCrew/pull/43309) source checkouts prefer the built-in engine (CrysisDeu) | `acp/harness/kas.py`, `acp/kas_route.py`, `config/loader_config.py` | route choice takes the account (§3) |
| [#47356](https://github.com/kirodotdev/KiroCrew/pull/47356), [#47357](https://github.com/kirodotdev/KiroCrew/pull/47357) Kiro Workflows engine and routes (romdr) | `acp/runtime_*`, workflow wiring | a workflow run inherits its session's binding (§2) |
| [#49006](https://github.com/kirodotdev/KiroCrew/pull/49006) app connection tools with crew's sign-in (buluoray) | `apps/*` | app calls use the default (§7) |

Each code PR re-reads these before it opens.

## Sensitive Change Review

The Sensitive Change Review gate watches these globs
(`.github/scripts/sensitive_change_review.py` at `6c2666442c`):

```text
src/kiro_crew/sandbox*.py
src/kiro_crew/security/*
src/kiro_crew/secrets/*
src/kiro_crew/log_redaction.py
src/kiro_crew/snapshot_redact.py
src/kiro_crew/apps/scrub_sdk.py
src/kiro_crew/hooks.py
src/kiro_crew/hook_runtime/*
src/kiro_crew/deny_guidance.py
src/kiro_crew/platform/security_authority.py
src/kiro_crew/agent_sdk/tool_gate.py
src/kiro_crew/acp_tool_gate.py
src/kiro_crew/builtin_skills/security-conductor/rules-of-engagement.json
src/kiro_crew/builtin_skills/security-conductor/golden-paths.json
src/kiro_crew/security_posture.py
src/kiro_crew/security_posture_*.py
src/kiro_crew/computer_use/gate.py
src/kiro_crew/dashboard/handlers/*redaction*.py
.github/workflows/sensitive-change-review*.yml
.github/scripts/sensitive_change_review.py
```

**The design edits none of them.** The named vaults live inside the directory all
three masks already hide as a whole:

- File tools: `"kas"` is in `_CREW_SECRET_LEAVES` (`security/paths_lists.py`),
  whose comment says "Fence the whole `kas` dir", and every leaf is joined into
  `_SENSITIVE_HOME_DIRS` under each Crew home prefix (`security/paths_lists.py`),
  so every path under `<data_home>/kas` is denied.
- OS sandbox: `"kas"` is in `_CREW_HIDDEN_LEAVES` (`sandbox_leaves.py`),
  bind-masked in every mode, so files created under it after a sandbox starts are
  not visible inside it.
- Pre-created mask target: `"kas"` is in `_CREW_PRECREATE_HIDDEN_DIR_LEAVES`
  (`sandbox_precreate.py`), so the directory exists to be masked before the
  first sign-in.

`<data_home>/kas/accounts/<id>/.vault/` and the binding records under
`<data_home>/kas/bindings/` are under all three. This is where the
protection already lives, not a moved check.

Four ways an implementation could still reach a watched file, each avoided by
the design:

1. **A redactor call.** `NON_EGRESS_REDACTION_MODULES` (`security_posture.py`)
   has a drift guard that requires every module calling a redactor to be listed.
   New code returns token-free category strings, as `acp/kas_host_auth.py` does
   today, and calls no redactor.
2. **A new internal read.** `_INTERNAL_READ_ALLOWLIST` (`hooks.py`) lists
   fixed-path reads of sensitive files. Named vaults are read only through
   `TokenStore` and `SecretVault`, which open their files directly as today;
   nothing reads them through `safe_read_file_internal`.
3. **The vault class.** `SecretVault` (`secrets/vault.py`) takes its directory
   as an argument, so a store per account needs no change to it.
4. **The masks.** No new leaf is needed, because `kas` covers `kas/accounts`.

If an implementation PR finds it cannot avoid a watched file, it stops and brings
the edit, the reason and the alternatives to a maintainer before writing it.

## Migration plan

Each phase is one PR, passes CI alone, and leaves every path fail-closed. The
cut is storage, then identity and binding, then dashboard, with three
constraints found in the code:

- Phase 1 stores named sign-ins but runs no process on one. The `system`
  fingerprint is untouched, because named vaults sit in their own directories
  (`TokenStore`, `auth/store.py`; `vault_identity_fingerprint`, `auth/bridge.py`),
  so nothing named can be retired, stamped or leave its identity yet.
- Identity retirement assumes one identity per gateway (§5), so the
  per-account process identity (the harness's `spawn_account`, the callback's
  `account=`, the spawn refusals of §4, the per-account stamp and sweep) lands at
  the head of Phase 2, in the PR where `_acp` first passes an account and a
  process first runs on one. Shipped earlier, those pieces would have no
  production caller.
- Phase 1 binds no session. A cut that let `kirocrew chat --account` run in
  Phase 1 was considered and dropped: a terminal chat's Crew tools create gateway
  work (subagents, sessions, crons) under the shared `cli_chat` key, which
  carries no binding, and closing those exits before Phase 2 would need a refusal
  in the tool gate, a watched file. So every session runs on `system` until
  Phase 2 binds sessions and closes those exits in the same PR.

If the PR size gate splits Phase 2, the split stays fail-closed: the first part
binds sessions, keys the processes and makes children inherit, but ships no
`default` (new sessions bind to `system` or an explicit pick), refuses every cron
creation or update for a named-account session or account (the MCP `cron_add`,
`POST /api/crons`, `PATCH /api/crons/{id}` and `kirocrew cron add` alike), and
skips helper turns for a named-account session; the second part adds the
default, stamps crons and adds the per-account background runtime.

### Phase 1: several sign-ins held at once

Built as "Phase 1a" in [#49737](https://github.com/kirodotdev/KiroCrew/pull/49737).
Per-account `TokenStore` with its id validation and per-level link refusal (§1);
`agent.kas_accounts.labels`, read through one accessor module and with no
`default` subkey yet; `kirocrew kas login|whoami|logout --account` and
`kirocrew kas accounts list|remove`, the CLI being the only caller; removal
(§1); the refusals on the hosts of §1; the CLI's own readers of §7 (`_whoami`,
`_logout`, `_login`, and `describe_vault_identity` taking the account's store).
Every other §7 reader stays `system`. The `account` field on the
`/api/kas-login/*` routes and the per-account login services behind it move to
Phase 3, with the Settings card that is their first caller; renewal of named
vaults by the sign-in refresher moves to the head of Phase 2, because no session
reads a named vault before then (a named sign-in keeps its refresh token, so
`KasToken.is_usable` in `auth/store.py` still reads it as usable). What a user
gets: several sign-ins held at once, each signed in and out from the CLI on its
own and reported by `whoami --account`, while every session still runs on
`system`.

*Exit criteria:*

- Two named accounts and `system` are signed in at once; signing out of one
  leaves the other two signed in (`kirocrew kas whoami --account` for each).
- A named account never falls back to the `system` vault: a failed, missing or
  removed named sign-in reads nothing from it.
- `TokenStore(data_home, account=...)` refuses an id outside `[a-z0-9-]{1,32}`
  and `system` as a named id; a link planted at `kas/accounts`, at
  `kas/accounts/<id>` or at its `.vault` is refused; each level is created
  owner-only.
- Removing account A while a sign-in to A is pending stores nothing when that
  sign-in completes.
- The `/api/kas-login/*` routes and the sign-in refresher are unchanged from
  main and use the `system` sign-in only.
- `--account` is refused in
  machine mode (which a managed box runs in), and on a workload-identity,
  pod-host, LTS or edition start URL gateway. A gateway that only provisions
  managed boxes is not refused: `lane_enabled` (`managed_env/settings.py`) is that
  provisioning switch, not a marker of a managed box, and the lane's own
  credential (`vault_credential`, `managed_env/core_signin.py`) stays `system`.
- The remote sign-in path stays `system`-only: a test pins that the commands
  `cloud/login.py` drives (`kirocrew kas login|whoami|logout`) never pass an
  account, and that `local_vault_identity` and `lapsed_local_vault_sign_in`
  (`cloud/login_target.py`) read the `system` store.
- Signing in to or out of a named account from the CLI has no process side
  effect: the `system` fingerprint is unchanged, so the gateway closes no
  browser relay and runs no sweep.
- With no `agent.kas_accounts`: the committed launch goldens
  (`test/test_acp_launch_goldens.py`) and the config baseline are unchanged in the
  diff; a new golden pins the `system` fingerprint over a fixed fixture vault; no
  `kas/accounts` entry appears in the data home; CLI output is unchanged.
- The Sensitive Change Review check does not request review on the PR.

### Phase 2: process identity and binding across the gateway

At its head, the sign-in refresher renewing each configured account's vault
(§5), and the per-account process identity: `spawn_account` on the harness
(unset means `system`), the token callback with `account=` including its pod and
workload-identity branches (§7), the spawn-time refusals of §4 (no cli-owned
plan, no API key, the hosts of §1, the sign-out replacements), and the
per-account fingerprint, spawn stamp, sweep and sign-out retirement (§5), with
the §7 readers that serve them. Then `agent.kas_accounts.default`; the binding records under `kas/bindings/`, the
`system` records written when the first named account is added, a durable key
per terminal chat, and `_acp`'s `kas_account`
kwarg for every source in §2, `kirocrew chat --account` included; inheritance for
subagents, `spawn_continue`, workflow steps and authoring, sessions created by a
session, and cron jobs (stamp at `add_job`, refusal of an `env` `KIRO_API_KEY`
on a bound job); the backend-switch refusal of §2; the `system` pin of §4;
`ChatRuntimeKey`,
subagent host, warm-pool and workflow-step keys (§3); failover off for named
bindings; the per-account background runtime and the rulings of §6; usage per
account (§7); `GET/PUT/DELETE /api/kas-accounts`; `kas_account` on the chat create
request and on session, cron and subagent rows.

*Exit criteria:*

- The refresher refreshes each configured account's vault, and a named vault's
  renewal changes nothing for `system`.
- Two harness instances with `spawn_account` A and B, in one test, each get their
  `_kiro/auth/getAccessToken` answer from their own vault; with `account=A` the
  callback refuses on a workload-identity host and does not ask a pod's host when
  A's vault is empty.
- Signing in to B, or signing out of B, retires no process of A or `system`;
  signing out of A retires only A's processes, and a spawn for A afterwards is
  refused with the sign-in text and starts nothing.
- A spawn for a named account with an empty vault is refused and never planned
  cli-owned; with `agent.kas_api_key_sign_in` on and `KIRO_API_KEY` set the key
  does not reach the child; a named account signed in on an edition start URL is
  refused at spawn (`stored_sign_in_registered` reads that account).
- A process stamped for B is not flagged by the stamp check while the default's
  fingerprint is unchanged, and `holds_kiro_process_of_unknown_account` does not
  count it as a process of an unknown account.
- A governance refusal on a B process is judged a sign-in problem only from B's
  vault (`sign_in_refused` in `acp/runtime_session_load.py`).
- A dashboard chat bound to A, a Slack thread created while the default is B, a
  `kirocrew chat --account A` and a cron job added from the A chat each run on
  their account; after a gateway restart each resumes on the same account.
- Changing the default from A to B leaves every A-bound session, subagent and cron
  on A; only sessions created afterwards bind to B.
- A subagent, a `spawn_continue` after its parent ended, a workflow step, a
  `session_create` child and a cron run each carry the parent's or job's account;
  none joins a process of another account (sharing, subagent host, warm pool,
  workflow step).
- A failover chain does not hop for a named binding on `auth` or `usage_limit`.
- A chat title and a consolidation pass for an A-bound session run on A's
  background process; knowledge extraction runs on the default.
- An A-bound chat's usage reading is A's; the header pill reads the default.
- Removing account A: A-bound sessions and crons refuse and name A; nothing runs
  on another account.
- With no `agent.kas_accounts`: the committed goldens stay unchanged in the
  diff, with new goldens for session-map bytes, `ChatRuntimeKey`, the warm-pool
  key, slot metadata, cron job bytes and the `cli_chat` key; no `kas/bindings/`
  directory is created.
- A binding forged into `session_map.json` or slot metadata changes no
  session's account; a session created by an agent cannot name an account.
- Two plain `kirocrew chat` runs started before and after a default change bind
  to the old and the new default; `--continue` and `--resume` keep each run's
  own account, and a run record edited to name another run's key is refused; a
  `cli_chat:<id>` session is classified as the `cli` surface.
- A label added by `kirocrew config set` triggers the same `system` backfill as
  one added by `kirocrew kas login --account`.
- With `work_ledger.remote_dispatch` on, a worker dispatched from an A-bound
  session is placed locally or refused, never on a peer.
- With a named account configured, a `system`-bound session whose `system`
  sign-in is switched, signed out or replaced by the cli-owned or API-key
  fallback is refused until the owner accepts the new identity for it; a
  rotated `KIRO_API_KEY` or a kiro-cli sign-in change does not refuse a session
  whose route is Crew-owned, a locked-store read refuses nothing, and a gateway
  restart with the same key refuses no API-key-route session.
- With A and B both recording model catalogs, each keeps its own; B's recording
  leaves A's snapshot in place.
- With a named account configured, a `system`-bound subagent gets no failover
  hop on `auth` or `usage_limit`.
- A script cron that opens a chat binds it to the job's stamp, an app that opens
  one binds it to the default, and either naming a different `kas_account` is
  refused, and so is one from a caller with dashboard access who is not the
  machine owner; only the machine owner's request picks an account.
- A side chat, a reply thread and the prompt optimizer for an A-bound chat run
  on A.
- A webhook agent run, the heartbeat and a task refinement start with a named
  account configured; every `get_or_create` call site has a rule in the test
  list.
- Signing a different identity in under id A refuses A-bound sessions until the
  owner accepts the move, at sign-in or per session; a binding created while
  the confirmation is open is counted in it.
- After the default changes from A to B, the next knowledge extraction and warm
  connection mint run on B; a dynamic card and a decision-model check for an
  A-bound chat run on A; suggestions read no A-bound session.
- With named account A as the default and `system` signed out or signed in as
  another identity, an MCP connection sign-in on KAS runs on A; a KAS spawn whose
  context names no account is refused while a named account exists.
- Every caller of `background_turn` and `run_bg_oneliner` has a ruling in a
  test-held list; an A-bound chat's title, summary, tags and consolidation run
  on A's background process.
- The Sensitive Change Review check does not request review on the PR.

### Phase 3: dashboard and docs

The `account` field on the `/api/kas-login/*` routes, with one login service or
flow per account (§1) and the dashboard's own §7 readers (`vault_identity_sync`
and the `kirocrew doctor` lines); the Settings account list, the new-chat
account select, the account label on the chat header, cron rows and subagent
cards, the usage readout's account name, and the user docs
(`src/kiro_crew/docs/configuration.md`, `src/kiro_crew/docs/getting-started.md`)
and the module spec (`docs/system-specs/modules/kas-auth.md`). Today's
behaviour for `system` is already in those two docs, added by
[#49485](https://github.com/kirodotdev/KiroCrew/pull/49485) (merged); this phase
adds the named accounts beside it.

*Exit criteria:*

- A sign-in begun for A cannot be polled, cancelled or completed into B, and
  gateway shutdown closes every account's pending sign-ins.
- The routes' `account` field is refused on the same hosts as `--account`
  (Phase 1).
- Signing in to or out of account A from Settings closes only A's browser
  relays and retires only A's processes (`_close_browser_relay_crews`,
  `_retire_runtimes_after_sign_out`, `dashboard/handlers/kas_login.py`).

- From Settings an owner adds an account, signs in, sets it as default and
  removes it; a non-owner gets 403 and a SEL row on every account route.
- The label shows on a bound chat, its cron row and its subagent card, and does
  not show when no named account exists (screenshot of each, light and dark).
- The docs say which account each kind of background work uses.

## Security considerations

- **No credential leaves the vault.** Config holds ids and labels. The token goes
  to the engine over the existing callback, never in the environment. The API
  returns state, never tokens or e-mail. No new readable path is created (see
  Sensitive Change Review).
- **Billing attribution is enforced by refusal, not by convention.** Every exit in
  §4 is a refusal with a test.
- **The binding cannot be forged by the agent it governs.** It is read only from
  the gateway-only store under `kas/bindings/` and the sealed cron store (§2),
  never from the agent-writable session map or slot metadata.
- **Data boundary.** Background work that reads one session's text runs on that
  session's account (§6), so a client session's text does not go to another
  subscription's helper process. Two exceptions remain, and the docs say so:
  - knowledge extraction: a document added to the knowledge base, from any
    session, is extracted on the default;
  - the shared memory store: a session's consolidation pass writes history,
    preferences, projects, lessons and semantic memory into the shared memory
    stores (the consolidation pass, `history_consolidation_pass.py`), which every session's
    prompt reads (`MemoryStore._history_section`, `memory.py`) and which suggestions and tips
    read (`_build_context` in `suggestions.py` and `tips.py`). So text derived
    from an A-bound session can reach B-bound sessions and default-account
    helpers. This RFC does not partition memory by account; open question 2 asks
    a maintainer whether to accept that for v1 or to partition the store first.
- **Owner-only.** Account changes are owner actions; agents cannot write
  `agent.kas_accounts` and cannot pick an account for a session they create
  (they inherit theirs).
- **Audit.** Every account change and refusal is a SEL row (§8).

## Alternatives considered

1. **Swap the one vault's credential.** Today's model; moves every session (above).
2. **One gateway per account.** Doubles every process and splits the dashboard.
3. **Expose a per-account credential directory to the child**, as Premshay's draft
   does for Claude Code and Codex. On KAS the engine never reads a credential
   home when Crew owns auth; the callback is enough, so nothing new is exposed.
4. **Bind the account per turn instead of per session.** The callback carries no
   session id and the engine caches its token, so a process cannot change account
   between turns.
5. **Re-resolve the default on every spawn.** Simple, but a default change would
   move running work, which the second comment on #4184 rules out.

## Open questions for a maintainer

1. Is `agent.kas_accounts` (flat, KAS only) the right config key, or should it be
   `agent.accounts.kas` to leave room for other harnesses later?
2. Data that crosses accounts by design in v1: knowledge extraction runs on the
   default, and the shared memory store (history, preferences, projects, lessons,
   semantic memory) is read
   by every session and by default-account helpers (Security considerations).
   Accept that for v1, or partition memory by account first? Recommended:
   accept for v1, because billing for each turn is still bound, and partition
   memory in a follow-up RFC.
3. Should a named account be offered on a remote or managed instance in a later
   RFC, or stay local-only? In v1 a managed box runs in machine mode, which
   refuses named accounts; the gateway that provisions managed boxes keeps the
   lane's credential on `system`; the remote sign-in path passes no account; and
   a named sign-in typed directly on a remote box is not detected, because a
   remote gateway carries no marker that it is one.
