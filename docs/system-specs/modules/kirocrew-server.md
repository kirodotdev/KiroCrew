# Kiro Crew Server

Owner: `kiro_crew.kirocrew_server`. The server an organization runs itself so its
people can sign in with their own identity provider and lend their desktop Kiro
Crew clients the organization's runner pools.

## 1. Purpose and boundaries

The server is for desktop Kiro Crew clients to interact with. It runs no Kiro
and hosts no Crew: every Crew is a person's own desktop (or self-run) gateway,
and multiplayer lives in that client ([shared-crew](shared-crew.md)), which
talks to this server. What the server does:

* **Identity.** People sign in to the server with the organization's OpenID
  Connect or SAML 2.0 identity provider (Okta, Entra ID, Google Workspace,
  Keycloak, ADFS, any compliant issuer), or with a local account an admin made.
  The server is the only authority on who is a member.
* **Connecting a client.** A Kiro Crew client gets a member API token through
  the server's connect page (section 5, "Connecting a Kiro Crew client"), which
  tells the person what it grants: see the runner pools they can use, and lease
  runners from them as themselves.
* **Runners and runner pools.** Machines the organization deploys register as
  runners and serve leases from runner pools (section 4): a chat's workspace,
  or a runner an agent borrows for a step. The server provisions compute only
  for a pool an admin points at a cloud sandbox provider (section 4, "Cloud
  sandbox pools").
* **Harness sign-ins.** Each member keeps the sign-ins their chats on runner
  pools use (section 4, "Harness sign-ins").
* **Secrets.** Each member keeps GitHub tokens, AWS profiles, variables and
  files that their chats on runners start with (section 4, "Secrets for chats").
* **Shared folders.** A folder is a named workspace on a pool that its owner
  shares with people and groups; everyone it is shared with chats in it from
  their own client, and its turns run on the runner. A person may share a
  folder of their own computer the same way and keep running it there: its
  turns are posted to the server for the others (section 4, "Shared folders").
  One chat shared on its own is a shared session, not a folder.
* **Administration.** Members, runners, pools, metrics, the audit log, settings,
  first boot and local accounts, through the JSON API and the server's
  own portal.

Not in scope: billing, and any model credential of the server's own. Which
account a chat runs on is the person's: their client's sign-in, or the harness
profile they stored here.

## 2. Members

A member is one person the identity provider asserted, keyed by
`(provider id, issuer, subject)`: for OpenID Connect the issuer and `sub`, for
SAML the IdP's entity id and the `NameID`. Email and display name are labels: two
providers asserting the same email are two members. A member's id is `m-` plus
lower-case base32 characters of a SHA-256 over the key (`ids.member_id_for`). It
is stable, opaque and never an email. The server's own sign-ins key their
members the same way, local accounts under provider id `local` and developer
sign-in under `dev`, so a configured provider (OIDC or SAML) may not take either
id: one named `local` with issuer `local` would mint each local account's member
id from a `NameID` of its username. The provider id is part of the hashed key,
so reserving the two ids is what keeps the namespaces apart; existing member ids
do not change.

| Field | Meaning |
|---|---|
| `role` | `member` or `admin`. Admins manage runners, pools, members, settings and the audit log. |
| `status` | `active` or `disabled`. A disabled member's sessions and tokens stop working at once: every request reads the status. What runs for them stops too (below, "Disabling a member"). |
| `groups` | The identity provider's groups claim (SAML: groups attribute), refreshed at each sign-in. A pool whose members name a group admits whoever holds it from the same provider now. |
| `local_groups` | The groups an admin put the member in on this server (below, "Groups kept on the server"). A sign-in never changes them. |
| `last_seen_at` | When the member last signed in, by any way (a provider, a local account's password, first-boot setup); `null` until then. |

A member's email is **verified** (`members.email_verified`, refreshed at each
sign-in) when an OpenID Connect provider said `email_verified`, when it came in a
SAML assertion, when an admin set it on a local account, or on a developer
sign-in. Only a verified email is matched (`admin promote`), listed in the
directory or as a person's label (`api_account.person`), or found by a
directory search: an unverified one is a label its holder chose, and matching it
would let a person claim a colleague's address before the colleague first signs
in.

A group is always the group **one identity provider** sends: two providers (a
corporate SAML and a partner OIDC, say) can each send a group named `eng`, and
admitting one must not admit the other's members. The directory's groups and a
pool's group members are therefore `<provider>:<group>` (`config.group_key`; a
provider id never holds `:`).

### Disabling a member (`pools.disabled_members`, `store_disabled_members`)

`PATCH /api/v1/admin/members/{id}` with `status: disabled` records
`members.disabled_at`, signs the member out, and wakes the lease sweep:

- **Their leases.** A waiting lease leaves the line: back to its snapshot when it
  has one, else ended. An active one is held for its own `hold_minutes`, as if
  they had released it, though a limit on held leases never ends it. Its runner,
  and that of a lease already held, gets one `lease_stop`: it ends the agents,
  commands and leftover processes and takes the secrets back. The folder stays.
  Enabled again within the hold, the member goes on from there; after it, the
  lease is saved, suspended or ended as any other.
- **Shared folders** they own or were shared are not held while others can use
  them. Their `lease_stop` has `alone: false`: only the agents that run on that
  member's sign-in end, with what the member had queued.
- **Open connections** are shut out at once with `not_shared`, and are closed so
  that they dial in again when the member is enabled.
- **Stored sign-ins and secrets** stay for `KEPT_SECONDS` (7 days), so a member
  enabled again in that time loses nothing. After it, the server's upkeep deletes
  them (audited `member.secrets_deleted`).

### Groups kept on the server (`store_member_groups`, `api_member_groups`)

An admin also keeps groups by hand, beside the provider's: for a server with no
groups claim, a local account, or a team the identity provider does not model.
Each (`mg-` id) has a name unique on the server whatever its case
(1 to 64 characters, inner whitespace folded) and its members; a member's
place in them is `members.local_groups_json`, beside the provider's
`groups_json`, so every read of a member carries both and a sign-in, which
rewrites only `groups_json`, leaves it alone. Its key is `local:<name>`
(`store_member_groups.local_group_key`): `local` is the server's own provider
id, which no configured provider may take, and a local account has no provider
groups, so no provider's group shares the key. `Member.group_keys` holds both
kinds, so a folder share, a pool's members and a compute group's members admit
a member through one exactly as through a provider's group, and the directory
lists every one (`store.groups`), so a share picker offers it.

- **Rename.** Every grant naming the old key (`folder_shares`, `pool_members`,
  `compute_group_members`) and every member's name for it follow, in the same
  transaction.
- **Delete.** Removes the group, each member's place in it and every grant
  naming its key, in the same transaction: a group made later under the same
  name is given nothing the deleted one had.
- **Routes.** `GET/POST /api/v1/admin/groups` (the list paged by name), `PATCH/DELETE .../{group_id}`
  (admin; writes session only). A view is `{id, name, key, members: [person],
  created_at, updated_at}`; `members` on a write is the member ids, replacing
  who it holds (at most `MAX_GROUP_MEMBERS`). A name another group holds is
  `name_taken`, a member id that names nobody `unknown_person`. Audits
  `member_group.create`, `.update` (the keys changed; a rename's `name` and
  `was`; who was `added` and `removed`) and `.delete`.
- **The portal.** *Members* ends with *Groups*: a row per group (its name, how
  many people and who), *New group*, and per row *Edit* (a dialog: the name,
  and people ticked from a filtered list of members) and *Delete* (confirmed).
  A member's row lists their provider groups, then these.

The first sign-in creates the member when the provider's `allowed_domains` (the
email's domain, from a verified email only) and `allowed_groups` admit them; an
empty list admits anyone the provider signs in. `admins` in the config and a
provider's `admin_groups` make a member an admin at sign-in.

A **local account** is a member an admin creates on the server itself (section
8): provider `local`, issuer `local`, subject its username. It signs in with a
password instead of an identity provider and is otherwise a member like any
other.

## 3. The public host

The server serves only its public host: a request naming any other `Host` is
421. It hosts no Crew: each Kiro Crew runs on its person's own computer, and the
server gives it runners, shared folders and a place to sign in.

## 4. Runners

### Registered runners (`kirocrew_server.sandboxes.runners`, agent `sandboxes.runner_agent`)

A runner is a machine the organization runs `kirocrew server runner` on.
It registers with a one-time registration token (`pcreg_`, minted by an admin in
the portal or with `kirocrew server admin registration-token`) or a
pool's enrollment token (`POST /runner/v1/register`), keeps the runner token it
gets in an owner-only state file (in memory only with `--ephemeral`), then
long-polls `POST /runner/v1/poll` (at most 25 s, woken when work is queued) and
answers with `POST /runner/v1/report`; every body is bounded and every decision
audited. The work it is handed is a pool lease's: `lease_start`, `lease_exec`,
`lease_save`, `lease_suspend` and `lease_end` (`pools.leases.LEASE_ACTIONS`).
Queued work never holds a secret: a snapshot's key is read only when the runner
claims the work, and travels in that one poll answer (`secrets`). The agent
reports every item of a poll before it polls again, so work a runner still holds
claimed when its next poll begins was lost with its poll answer: it goes back to
the queue, and after three claims fails with `lost` (audit `runner.work_lost`).
A runner's labels are its registration token's, or the ones it names at
registration, each of which the token must grant (`403 labels_not_allowed`
otherwise, the token left unspent): only an admin grants one. The portal mints
tokens with no labels; an admin labels a runner after it registers
(`PATCH /api/v1/admin/runners/{id}` `{labels}`, replacing its own) and a pool
(`settings.labels`, carried by every runner in it). A lease's `requires.labels`
matches a runner's own labels, its pool's, and the tags its facts give it
(`model.system_tags`: `os=<os>`, `arch=<arch>`, and `gpu` when it reports one),
so `os=macos` needs no admin step. An admin's label may not be one of those tags
(`400 invalid_labels`): a hand-set `os=macos` on a Linux runner would draw macOS
work to it. A runner's view carries `labels`, `pool_labels` and `tags`. The agent backs
off on failure and speaks `https://` to anything but loopback; a refused
registration (a 4xx other than 408 or 429, such as `labels_not_allowed` or a
spent token) ends it with exit 3 instead, since asking again gets the same
answer. Every runner makes itself non-dumpable
(`platform_compat.make_process_undumpable`).

### Runner pools (`kirocrew_server.pools`)

Design and phases: the shared runners RFC (`rfc-shared-runners`), proposed in its own pull request.
The package is `model` (settings, runner facts, requirements, demand: pure),
`placement` (which runner, pure, seeded), `store_pools` (the `PoolRecords`
mixin and the pool tables), `leases` (`LeaseService`), `runner_routes` (enrollment
and the runner-side routes) and `api` (the HTTP routes).

- **A pool** (`p-` id) is an admin's record: name, members (people and groups;
  `everyone` lets every active member in) and a settings document checked whole
  by `model.parse_settings`, which names the bad field (`invalid_settings`).
  Deleting one is refused `pool_in_use` while it has runners or live leases.
  Who may use a pool is decided by the compute groups that hold it, not its
  own members (below); its `everyone` and members still rule the desktops' pool,
  which no group holds, and the portal shows that toggle for that pool only.
- **Enrollment.** A pool token is `enroll` (`pcs_pool_`, reusable, expiring,
  at most 16 live per kind) or `scale` (`pcs_scale_`, reads demand only). Only
  digests are stored. `POST /runner/v1/register` with `enrollment_token` joins
  the runner to the token's pool with the token's labels; a runner may not ask
  for labels the token does not grant (`labels_not_allowed`). Revoking a token
  with `?runners=true` also revokes every runner it enrolled.
- **Runner facts** (`os`, `arch`, `os_version`, `cpu`, `memory_gb`, `gpu`) come
  at registration and on each poll, folded to canonical names (`darwin` is
  `macos`, `aarch64` is `arm64`), bounded, unknown keys dropped. A lease's
  `requires` is matched against them; `facts_label` is what a picker shows.
- **Rotation.** `POST /runner/v1/rotate` answers a new runner token; the old one
  keeps working until the new one is first used, then `ROTATE_OVERLAP_SECONDS` (60)
  more so a request in flight lands. An answer that never arrives, or a token the
  runner could not keep, so leaves it the one it has, and its leases. A poll answers
  `rotate: true` once the token is `ROTATE_AFTER_SECONDS` (24 h) old, or while the
  new one is unused.
- **Drain.** `POST /runner/v1/drain` (the runner, on SIGTERM) or
  `POST /api/v1/admin/runners/{id}/drain` (`.../undrain` puts it back) stops new placements on a runner; its
  leases stay. A poll answers `draining`. Audit `runner.drain` / `runner.undrain`.
  A runner that drained itself writes `drained.json` in its state directory,
  and its next start sends `{"draining": false}` and removes it, so a service
  restart (SIGTERM, then a kill) does not leave it taking no work; a drain an
  admin set leaves no such file and outlives a restart.
- **Leases** (`l-` id; kinds `workspace` and `aux`; states `waiting`,
  `starting`, `active`, `held`, `saving`, `parked`, `ended`, `failed`). `POST /api/v1/leases` plans
  across the pools given in order: a plan no pool can ever meet is refused
  `unsatisfiable` (409) with the missing fact, a person outside every pool gets
  `not_member` (403), and a plan with no free runner leaves the lease `waiting`.
  The pool a lease lands on sets its hold and idle rules, at once or after a
  wait (`_landing_rules`): a hold somebody chose is kept up to that pool's
  `hold.max_minutes`, and the shortest idle limit set wins.
  A placed lease queues `lease_start` work (the work row names it in
  `lease_id`). The answer carries the lease's secret once (below). The runner's report turns it
  `active`. `release` holds it for the pool's `hold.minutes` (or ends it past
  `hold.per_person`), `resume` makes it active on the same runner, `DELETE` ends
  it, queueing `lease_end`. An `aux` lease is a runner an agent borrows for a step:
  it is capped by `aux.per_person`, and when it names a parent (a live lease of
  the same person, the chat's own) it ends with it (`parent_ended`); a chat
  on its own gateway borrows with no parent.
- **The sweep** (`LeaseService.sweep`, run by the `lease-sweeper` leader every
  `SWEEP_SECONDS` and on every change) ends expired holds, holds leases idle past
  `idle_minutes`, fails leases whose runner is revoked or unseen for
  `RUNNER_LOST_SECONDS` (`runner_lost`), and places waiting leases, recording
  each wait for the typical-wait figure `GET /api/v1/compute` shows. A lease is not
  idle while a command on it is open.
- **Work and reports.** A runner saves and restores snapshots beside its polls, as it
  runs commands, so one large folder does not make it look lost with every lease it
  holds. It sends what is done in as many reports as the 1 MiB body limit takes.
  Work it claimed and never reported is handed out again, and after
  `MAX_WORK_CLAIMS` (3) times counts as failed, which its lease is told.
- **Time the server was off** (`pools.leadership.Leadership`) counts against no
  lease or runner, whether the server was stopped, crashed or on a computer that
  slept. The loop's `leader_leases` row says until when it was led (a clean stop
  leaves the row, ended then; a crash leaves its last renewal, at most
  `LEADER_TTL_SECONDS` ahead), and taking it later is a lapse. The transaction
  that takes it moves `hold_until`, `parked_until` and `last_active_at` of every
  live lease on by the lapse (`give_back_lease_time`), so holds, parked leases
  and idle limits resume with what they had left, and leases do not all go idle
  at once into the `hold.per_person` cap, past which they end. From each start or
  lapse a runner has the whole `RUNNER_LOST_SECONDS` to poll again. Until it does,
  its leases neither expire nor idle; if it does not, they fail `runner_lost`. No
  new lease is placed on it meanwhile. The rows of spent ephemeral and retired
  runners wait from the start too. Token, sign-in and sandbox lifetimes are limits
  for security and cost, and do run on.
- **First come, first served** (`LeaseService._place_in_turn`). Waiting leases
  are placed oldest `requested_at` first (then id), the line `availability.position`
  reports. A new request, or a parked lease resumed, that finds a runner free
  first lets every older waiting lease that competes with it try, oldest first,
  and is planned again on what is left, so a slot freed between two sweeps goes
  to the lease that has waited longest, not to whoever asks next. Two leases
  compete when they share a pool, directly or through a chain of waiting leases
  that share pools (`_waiting_ahead`). The line never blocks on a lease that
  cannot use what is free: one waiting for another OS, labels it lacks, or past
  a per-person cap is passed over, and a younger lease that fits is placed.
- **Cleanup when a lease ends** (`model.CleanupSettings`, `LeaseService._queue_end`,
  `_retire`, `_sweep_retiring`; the agent's `sandboxes.runner_lease_purge`).
  A pool's `settings.cleanup` says what happens on the runner once a lease
  there ends for good: an end, an expired hold, or a hold saved to a snapshot
  (the folder leaves the runner then too), never an idle release into a hold.
  Both switches are on by default and an admin turns either off in the pool's
  panel. `purge` rides `lease_end` (`{"purge": true}`): besides the folder and the
  agent's `kcw-` container, the runner removes every container the lease ran,
  found by the `kirocrew.lease=<id>` label each carries (and by name, for one
  started before the label), with `rm -f -v` so their anonymous volumes go too
  (a stopped command's `kcl-` container keeps running otherwise), and when its
  own user cannot remove the folder (a nested engine's files) clears it from a
  throwaway container of the lease image as its root, no network, only that
  lease's folder mounted. `retire_runners` applies only where an autoscaler
  starts the next runner (`autoscale.max` above 0, not an `ephemeral` pool,
  which exits after its lease anyway) and only to a runner enrolled into that
  pool (never the static pool's or a desktop): the runner is marked `retiring`
  and draining (audit `runner.retire`), a poll answers it `retire: true`, and
  the agent exits once its leases end and writes `retired` in place of its token
  so a restart on that machine serves nothing. Once it holds no lease and has
  reported its work (or is unseen past `RUNNER_LOST_SECONDS`) the sweep sets its
  status `retired`, which refuses its token (audit `runner.retired`), and keeps
  the row `RETIRED_KEEP_SECONDS` (15 min) so the scaler, which reads
  `retired_names` in the demand, terminates its EC2 instance
  (`terminate-instance-in-auto-scaling-group`, decrementing the group). A fresh
  machine joins through the enrollment token when demand wants one.
  A lease failed `runner_lost` queues no `lease_end`, so a runner that comes
  back lists the lease folders it keeps in each poll (`leases`) and the answer's
  `stale_leases` (`pools.lease_cleanup`) names each one no live lease placed on
  it owns, with `purge` when that lease's pool purges; the agent clears it as
  it would at `lease_end`.
- **Snapshots** (`pools.snapshots`, the runner's `sandboxes.runner_snapshots`).
  Off by default on a runner pool (`snapshots.enabled`) and on by default for the
  chats in cloud sandboxes, whose setting's `snapshot_days` decides there instead
  (`LeaseService._snapshot_days`). Where on, a `workspace` lease that would end
  because it is idle (an expired hold, no hold, or past `hold.per_person`) is
  `saving` instead: the server
  mints a key, seals it (`lease_snapshots.key_sealed`, context
  `lease-snapshot:<id>`) and queues `lease_save`; the key rides only in the
  claimed item's `secrets`. The runner packs and encrypts the folder and uploads
  it with `PUT /runner/v1/snapshots/{id}` (the saving runner only, while pending,
  at most `MAX_SNAPSHOT_BYTES`, and never into the server's last `MIN_FREE_BYTES`
  of disk, `507`); the server hashes it into
  `<home>/snapshots/<id>.snap`. A good report parks the lease (`parked`, no
  runner, until `parked_until`) and queues `lease_end` for the folder; so does a
  failed one whose upload the server has. After any other failure the lease is
  `held` again with the reason in `detail`, and saved again a minute later, then
  after twice as long each time; its owner may resume it meanwhile, which starts the
  count over. After `SAVE_ATTEMPTS` (5) it ends `snapshot_failed`. `resume` puts a parked lease back to `waiting`,
  and its `lease_start` carries `restore` so the runner `GET`s and unpacks it.
  A lease with a snapshot whose runner is lost, whose start fails or that no runner
  can take any more parks again on it, with the reason in `detail`, and the work it
  left open is dropped. A chat opened while its folder is being saved asks for it
  back once it is; one parked again while it waits is told the `detail`. Ending a
  lease deletes its snapshots; the sweep ends a lease parked past its retention
  (`snapshot_expired`).
- **A lease's secret** (`pools.lease_access`, header and code in
  `connected_servers.lease_secret_contract`). `POST /api/v1/leases` answers
  `exec_secret` (`pcs_lx_`) once and the server keeps its SHA-256
  (`runner_leases.exec_digest`). Everything that reaches inside the lease takes
  it in `X-Kirocrew-Lease-Secret` beside the owner's member token: `.../exec` and
  its results, `.../uploads`, `.../collected` and `.../session`. So
  a member token alone opens none of its owner's running workspaces. Without it,
  or with a wrong one, an HTTP call is refused 403 `lease_secret_required`; a
  WebSocket is accepted, sent one `error` frame with that code and closed, because
  a chat shows a frame's message and only redials on a 403 (a refused socket does
  not take a held lease back). Someone who is not the owner gets 404, secret or
  not. Listing, reading, holding, resuming and ending a lease take no secret (the
  portal and an administrator do those). A lease's `needs_secret` says whether it
  has one. A shared folder's does not: the server asks for that lease itself
  (`request(with_secret=False)`) and its rule is "Shared folders".
- **Commands on a lease** (`pools.store_execs`, `LeaseService.exec`).
  `POST /api/v1/leases/{id}/exec` (the lease's owner only, admins included in
  that rule, with the lease's secret) queues `lease_exec` beside the lease's other work
  (`enqueue_work(supersede=False)`), wakes a held lease, audits `lease.exec`, and
  answers 200 once it finishes within `wait_seconds` (at most 55) or 202 to poll
  with `GET .../exec/{exec_id}?wait=`. The runner runs it in the background,
  lists it in each poll's `working` so the server does not reclaim it, and
  reports its exit code and the last 64 KiB of output; a timeout kills its
  process tree. Ending the lease fails its open commands and stops them. A lease
  keeps its newest 50 commands; they and their output stay readable for
  `EXEC_RETENTION_SECONDS` (7 days) after it ends, then `store.prune` deletes
  them, with any work a lost runner never reported. The audit entry, which holds
  the command's first 200 characters and no output, stays as long as the audit.
  Where it runs is the tenant boundary: in a fresh container of the runner's
  `--lease-image` (only the folder mounted at `/workspace`, every capability
  dropped, no new privileges), or as the runner's own user with a scrubbed
  environment. The second can read what that user can, so the agent refuses a
  pool runner that has neither a lease image nor `--ephemeral` (its token only
  in memory) unless the operator passes `--unisolated-leases`, and every runner
  makes itself non-dumpable (`platform_compat.make_process_undumpable`) so a
  command cannot read its memory or environment.
- **Metrics** (`pools.metrics`, `pools.store_metrics`, `pools.api_metrics`).
  `GET /metrics` answers Prometheus text to a `pcs_metrics_` bearer token an
  admin mints (`POST /api/v1/admin/metrics-tokens`, at most 16 live, the secret
  in that answer only, revoked with `DELETE .../{id}`, both audited
  `metrics_token.*`); it is no member token and reads nothing else. An admin
  reads the same numbers as JSON at `GET /api/v1/metrics`, with each pool's wait
  p50 and p95 over the last hour. Series carry `pool` and `pool_name` and at
  most one bounded label (a state, a reason), never a person or a folder. Gauges are read at scrape time: `pcs_leases{state}`,
  `pcs_leases_waiting`, `pcs_lease_oldest_wait_seconds`, `pcs_runners{state}`
  (`online`, `busy`, `draining`, `offline`), `pcs_runner_capacity_slots`,
  `pcs_runner_used_slots`, `pcs_pool_desired_runners`,
  `pcs_snapshot_stored_bytes`. Counters and the `pcs_lease_wait_seconds`
  histogram (request to placement) are `pool_counters` rows bumped in the
  database as things happen, so every server process reports one total:
  `pcs_lease_failures_total{reason}`, `pcs_holds_expired_total`,
  `pcs_runners_lost_total`, `pcs_snapshot_failures_total{direction}`,
  `pcs_runner_token_rotations_total`, `pcs_runner_auth_failures_total`.
  `deploy/kirocrew-server/monitoring/` ships Prometheus alerting rules, a Grafana
  dashboard and the CloudWatch agent's Prometheus scrape for ECS;
  `test_kirocrew_server_metrics` pins that they name only series the export writes.
- **Files around a command** (`pools.transfers`, `pools.api_transfers`). The
  lease's owner sends a gzip tar (`POST /api/v1/leases/{id}/uploads`, at most
  64 MiB, audited `lease.upload`; a lease keeps its newest four) and names it as
  the command's `upload_id`; the command's `collect` paths (at most 64, each
  relative and inside the folder) are packed once it ends. The runner fetches
  the upload (`GET /runner/v1/leases/{id}/uploads/{upload_id}`), unpacks it over
  the folder with `tarfile`'s `data` filter, runs the command, packs the
  `collect` paths (a path whose real location leaves the folder is skipped and
  named in the command's `detail`) and stores them
  (`PUT /runner/v1/leases/{id}/execs/{exec_id}/collected`, at most 64 MiB)
  before it reports; the owner reads them at
  `GET /api/v1/leases/{id}/exec/{exec_id}/collected`. Only the runner the lease
  is placed on may fetch or store, and only the owner (not an administrator) may
  send or read. The files live under `<home>/transfers/<lease id>/`,
  owner-only, and go when the lease ends.
- **A chat on a runner pool** (`pools.session_channel`, `sandboxes.session_host`,
  the contract in `connected_servers.session_host_contract`). A chat whose person
  picked a pool runs its agent on the runner, so it keeps going while their
  computer is offline. The gateway takes a `workspace` lease for the chat; when
  the runner starts one it runs a **session host** for it (and, after the runner
  itself restarts, again for each lease folder a host already wrote to, once per
  process: `RunnerAgent._resume_hosts`, since no new lease start comes): one harness process
  per session key over ACP (stdio, newline JSON), started in the lease's
  container (`runner_lease_shell.LeaseShell`, names only on `docker exec`, values
  from the client's environment) or folder (on Windows the harness name is looked
  up on the lease's PATH, and an npm `.cmd` shim runs through `cmd /d /c`,
  `windows_launchable`), with `cwd` the folder and no file or terminal client
  capabilities. Its Kiro Crew **tool servers** (sessions, subagents, the board,
  memory, artifacts) run on the runner, on the chat's own Kiro Crew ("A runner
  chat's own Kiro Crew" below). The person's connectors, and Kiro Crew's own
  servers for a chat with none there (a shared folder's, an older runner), run on
  the person's computer: the chat's pipe
  client (`kiro_crew.remote_session.client --pipe ... --mcp-tunnel`, started in
  the harness's place and so under its sandbox, environment and folder) keeps
  every `mcpServers` entry of a `session/new` or `session/load` (array or an
  agent's map; a remote `http`/`sse` one is served on stdio there by
  `kas_http_bridge`, its headers kept there) and sends a placeholder naming its
  id instead (`connected_servers.runner_mcp_tunnel`); the chat's session token and
  key, which a shared claude runtime names in the request's harness environment,
  are taken out there and given to the servers it runs, so their calls are
  attested to the gateway and the runner never sees them; a local-only server
  (`session_environment.LOCAL_ONLY_SERVERS`: computer use, cron) is left out, by
  the runtime too (`acp.remote_engine.carried_servers`), so a session's start
  never waits for a server the engine was not told of, nor warns that it is missing
  (`left_behind`), and
  `kirocrew-core` refuses its local-only tools for the chat as for every remote
  session. The host swaps each placeholder for a bridge
  (`connected_servers.session_mcp_bridge`, `python3 -I -m` in a lease container, the
  runner's own interpreter for a folder lease) that reaches it through
  `.kirocrew-host/mcp.sock` in the folder (a folder lease: loopback) with the
  lease's tunnel key, and carries each line as an `mcp` frame
  (`sandboxes.session_mcp`): a channel opens on the client whose turn runs (else
  the sender's other client, else, with no turn, the client that last spoke for
  the session), so a tool acts as the person whose turn it is; it reopens, with
  the harness's `initialize` replayed, when that client changes; and a call with
  no client to carry it, or cut off when its client leaves (the server tells the
  host with a `left` frame), is answered with an error at once. Any other entry
  of the session's array is dropped, as before. The host dials
  `GET /runner/v1/leases/{id}/host` (runner token, that lease's runner only, a
  new leg replaces the old with close 4409) and redials with backoff; each
  client attaches at `GET /api/v1/leases/{id}/session` (whom
  `SessionChannel.admit` lets in: the lease's owner only, or for a shared
  folder's lease the rule under "Shared folders"; a held lease resumes; at most
  `MAX_CLIENTS_PER_LEASE`; audited `lease.session_attach`). The server strips
  `client`, `member`, `to`, `env`, `relayed`, `secrets` and `copies` (whether `fork_from` can name this
  lease, `fork_leases.copyable`) from a client frame, stamps the
  first two, and adds the sender's harness sign-in as `env` (or only what names it:
  "Sign-ins stay on the server" below) and their `secrets`
  ("Secrets for chats") to `initialize`,
  `session/new`, `session/load`, `session/resume` and `session/prompt` only. The host numbers
  harness notifications into `.kirocrew-host/history.jsonl` in the folder and
  replays them after a `hello`'s `since` (in a shared folder, the client's own:
  "Whose turn a frame belongs to"); a harness permission ask goes to the
  prompting client, else any client of the sender, else the turn's `mode`
  (`trust` picks the first allowing option, `ask` holds it until the sender
  comes back). An ask reaches clients under an id of the host's own and ends with
  the harness that made it, so a late answer never approves what the next harness
  asks. A prompt whose `env` differs from the running harness's restarts
  it and loads the session back. A client that comes back sends `session/load`
  (`session/resume` for a harness in `ACP_BACKENDS_RESUME_WITHOUT_LOAD`, which the
  host treats alike and sends itself, `session_open_state.restoring_method`): a
  harness that still holds the conversation is not asked again, and the host
  answers with what it said when it opened it (`modes`, `models`,
  `configOptions`, with later changes: `sandboxes.session_open_state`), since a
  client reads an answer without `modes` as a failed load and starts a new
  conversation. A harness started since then gets the client's own
  `session/load`, tool servers included, and its answer, refusal or not, is
  passed on. A client that stayed connected while the runner restarted prompts
  without loading, so the host keeps the tool servers each conversation was opened
  with (`session-tools.json`, their names and ids, never their `env`) and loads it
  back with them. A conversation held with no tool servers is opened again, on a
  new harness and between turns, for a client whose `session/load` names some.
  A load naming another conversation than the session's is refused. A client's
  `session/close` ends its own side: with a turn running it is answered and goes no
  further, else the harness lets go of the conversation and takes it back for the
  next message.
  A request the host cannot serve (a harness
  not installed on the runner, one that exits as it starts, whose stderr tail
  the answer quotes) gets a JSON-RPC error answer, never silence. Stdout lines
  that are no ACP frame join that tail, because `docker exec` prints a missing
  program there, and a harness that exits 127 (no such command, from a shell
  or a container's exec) reads "not installed on this runner" with what it
  printed. The answer's `data` is `SESSION_HOST_REFUSAL_DATA`
  (`acp/structured_error_data.py`) and its `message` a sentence, so the
  runtime shows that sentence instead of the raw `RPC error: {...}` frame. So
  do the gateway relay's own refusals (a server error frame, a start the runner
  never answered) and a harness that exits mid-request ("The agent on this
  runner stopped before it answered."). On the
  gateway, `RunnerSessionRelay` keeps the requests it sent until answered: a
  server `error` frame answers them with its message, a dial the server refuses
  (401, 403, 404: signed out, or a lease not theirs or gone) answers them too,
  drops what was not sent and dials again on the next message, a start request the
  server dropped while the host leg was absent is sent again every
  `HOST_ABSENT_RETRY_SECONDS`, and a start request (`initialize`,
  `session/new`, `session/load`) unanswered after `START_ANSWER_SECONDS` (under
  the runtime's own `initialize` timeout) fails with a reason. The lease carries no
  `label`: administrators read labels (a runner's page, the audit log), so a chat's
  title stays on its owner's computer and the portal names the lease by its kind
  (`leaseTitle`). The chat's start
  heading names the choice in words (`profile_name` on the slot environment
  read: the listed row, else the `label` saved on its choice row when it was
  picked, else the server's name), never its `ps-…` id. A host frame with `running` sessions keeps
  the lease from going idle, and so does a client's harness work
  (`ENV_METHODS`): it refreshes an active lease and takes a held one back
  (`SessionChannel._keep_placed`), since a chat's leg stays attached across an
  idle hold and its next message must not run held until the hold ends the
  lease and a new one is asked for.
- **A runner chat's own Kiro Crew** (`sandboxes.session_crew.LeaseCrew`,
  `connected_servers.lease_gateway`). A chat that names itself in `crew` on its
  start frames (title, agent, approval mode, YOLO; with `session/new`, `session/load`
  and `initialize` also its computer's governance files) gets one headless
  `kirocrew gateway` in its lease, data in `.kirocrew-host/crew`, so its tools
  work with that computer off. It costs about 400 MB of memory. A gateway that
  does not start leaves the tools on the computer.
  - **Identity.** The host hands each conversation over
    (`POST /api/runner-host/adopt`, the gateway's internal secret only). The
    gateway keeps one chat for it (`hosted_sessions.SLOT_PREFIX`) with the
    title, agent and approval mode the person's chat has, and answers a signed
    session token the tool servers carry. A turn on that chat attaches to the
    host's conversation (`contract.ATTACH_SERVER`, `session_attach`), never to a
    second agent; one prompt runs at a time and another client's waits.
  - **Chats that keep their tools on the computer.** A runner's Kiro Crew starts
    empty, so a chat with records on the computer stays with them
    (`RunnerCrewRows.keeps`, asked as its runtime starts): one with a board or
    opened sessions there, and one another
    chat there opened, which reports to that chat's board. Its start frames say
    `"tools": "computer"`, on which the host drops the chat's own Kiro Crew and
    opens the conversation again with the computer's tools. Every other chat is
    recorded as the runner's (`tools` on its choice row) and stays so.
  - **Its records.** The host hands the chat over again with the harness's id
    for the conversation (`conversation`) once the harness opened it. The gateway
    opens the chat's crew log under that id
    (`runner_host._open_log`), and `crew_log.resolve` names it while no turn of
    the gateway's own has attached, so the board and the sessions' lineage are
    recorded from the chat's first tool call.
  - **Policy.** The computer's `security_policy.json`, `admission_policy.json`,
    `denied_commands.json` and `profiles/` are written into the gateway's home
    before it starts; one that cannot be read stops the start.
  - **Trust and YOLO.** A runner chat has the ones it has on the computer, there and
    for the sessions and sub-agents opened in its lease. `crew` says the mode the
    chat holds (`mode`) and, beside it, the seconds left of the YOLO that reaches it,
    the gateway-wide one or its own (`yolo`, `runner_approvals.yolo_seconds`: -1 for
    one without an end, 0 for none). The host keeps that as a deadline on its own
    clock, so the YOLO ends there on time with the computer off, and the lease's
    gateway arms its own grant for what is left (`runner_host._set_yolo`, source
    `kept_yolo.RUNNER_SOURCE`, never restored by a restart: the host hands it over
    again). What asks under YOLO on the computer asks there too, and the policy files
    above can forbid it. A change counts at once: `RunnerApprovals` tells every awake
    runner of a chat with its tools there (`crew` op `about`), again for some minutes
    when it cannot be reached, and once as the computer's gateway starts. With that
    computer off nothing can say a change, so a YOLO "until shutdown" goes on until
    it is back. A shared folder's lease has no gateway and takes only the prompt's
    `mode`.
  - **Sandbox.** The lease is the boundary, as for the chat's own harness:
    `lease_gateway.write_settings` sets `agent.sandbox_allow_unsandboxed_exec` in
    the gateway's own config, so its sessions start in a container that has no
    sandbox inside. Nothing on the computer changes, and a policy that requires a
    sandbox still refuses them.
  - **Sign-in and secrets.** `adopt` carries the chat's harness sign-in and
    "Secrets for chats" variables, so its sessions run on them (a sign-in that stays
    on the server as a placeholder and the gateway program's own address). A changed set
    replaces the old one, and sessions restart their harness when idle.
  - **Sessions it opens.** They run in the same lease. Loops and
    `set_project` apply in the lease as their tool is called
    (`hosted_sessions.RUNNER_DIRECTIVES`); other directives reach the computer
    on the chat's stream.
  - **The computer's tools.** `lease_gateway.COMPUTER_SERVERS` stay there.
    `computer-tools` (`connected_servers.computer_tools`) lists and calls any Kiro
    Crew tool on the computer when the person asks for it, and the core tools
    that need the person (`PERSON_TOOLS`) act there while it is connected, else
    in the lease. A `session_create` with `fork_sandbox` acts only there ("Forked
    sandboxes"), and so do `runner_targets` and `runner_run` ("An agent on a runner
    borrows one").
  - **Asks with the computer off.** A permission ask nobody is there to answer is
    decided by the gateway's own approval path, where that path can decide as the
    computer would (`session_attach.LocalClients.decides`). Otherwise it waits for
    the person. It never decides in a shared folder's lease.
    - *Claude Code*: always. Its host asks and says what it asks about.
    - *Kiro*: a Kiro engine asks under limits only Kiro Crew enforces (the agent
      file's shell and write allowlists, its denies) and is never told of them. So
      the computer says them in `crew.rules` with each prompt
      (`dashboard.runner_chat_rules`, `agent_sdk.joined_session_rules`), and the
      gateway's session decides by them (`acp.remote_engine.joined_rules`). The
      prompt and the servers' keys are not among them. `rules` is `null`, and the ask
      waits, when something only the computer has would take part: a PreToolUse hook,
      a tool on the confirm or auto-deny list, a batch guard write command, a
      governance profile bound to the agent, an app's chat, an agent the engine
      brought itself, or a setting that could not be read. A computer too old to say
      `rules` leaves its asks waiting too.
    - *DeepSeek*: asks before every tool call because Kiro Crew's gate is in it (next
      bullet). Its computer says `rules` under the same conditions as for Kiro; they
      name the agent and no list, since `dsh` is told no agent file. They are `null`
      too when that file bans tools, which only the computer refuses.
    - *DeepSeek's gate on a runner.* `dsh` runs its tools unasked, so the lease starts
      it through `sandboxes.lease_deepseek`: the plugin is sealed and composed with
      `--patch`, `dsh` is booted once to prove that it loaded (the same check as on a
      computer, `acp.harness.deepseek`), and only then does the harness start. A gate
      that does not load starts nothing, and the chat shows why. A container writes the
      gate's files itself. A lease on the runner itself is given files in the runner's
      own data folder, which a desktop runner's sandbox keeps the agent from changing;
      a folder lease with no sandbox has no such fence, as for everything there. The
      computer starts no `dsh`, needs none, and keeps its provider key.
    - *A call past the gate.* The host sees every ask and every client's answer, so it
      keeps the record the tripwire reads (`acp.runner_gate.GateLedger`): a call that
      completes without a yes stops the harness, and the message says so. It says that
      it keeps it in `initialize` (`agentCapabilities._meta`), and only then do the
      computer and the lease's gateway leave the tripwire to it. An older runner says
      nothing, so there a DeepSeek chat still ends at its first tool call.
    - *What the gateway read of the turn.* It attaches in the middle of a turn, so
      the host first gives it the turn's start and the frames of each call still open
      (`session_live_turn.LiveTurn`, kept in memory, since the agent may write the
      history file). DeepSeek marks no turn's start or end, so there the turn starts
      with its prompt and the host tells the gateway when it ended. Past its caps the
      ask waits. An ask for a call the gateway never read is refused
      (`_refuse_unretained_provenance`).
    - *Every other harness* waits.
  - **Idle.** The host says `crew_busy` in `state` every `BEAT_SECONDS` while a
    turn, a session, a background task or a loop goes on
    (`GET /api/runner-host/activity`), which keeps the lease. A schedule alone
    does not.
  - **Shown on the computer.** `crew` frames carry byte streams and sign-ins to
    the gateway's port over a client leg that takes no conversation and is asked
    nothing. The server passes them only for the lease's owner and says so with
    `"crew": true` on `state`; a shared folder's lease drops them
    (`folders.admit_for`). The computer lists the sessions through a `runner`
    instance row (`instances.md` section 13).
- **Permanently deleting a chat** ends its lease, and with it the folder on the
  runner (`dashboard.deleted_runner_chat`, from the delete's teardown). The lease
  is left to the pool's own limits while anything else can be using it: another
  chat's row names it or is still to start as a copy of its sandbox, a sub-agent
  of the chat has not ended, or its own Kiro Crew has another session or cannot
  be asked. Closing a chat ends nothing, and a shared folder's lease is never
  ended this way.
- **Picking another runner for a started chat** waits for the person's next
  message, so the running reply and subagents finish on the runner they are on.
  The conversation moves and the old folder's files do not
  ([providers](providers.md#moving-a-started-chat-to-another-runner)).
- **Harness sign-ins** (`kirocrew_server.harness_sign_ins`,
  `store_harness_sign_ins`). Each member keeps, per harness, the
  environment variables that sign it in (`GET /api/v1/me/harness-sign-ins`,
  `PUT`/`DELETE .../{harness}`, API tokens allowed). Sealed with the server's
  secret box under `harness-sign-in:<member>:<harness>`; reads answer names and
  each value's `secret_hint` only; audits `harness_sign_in.set`/`.remove` carry
  names. At most 8 variables of 4,096 characters; a name that changes how a
  process starts (`PATH`, `HOME`, `LD_*`, `DYLD_*`, `PYTHON*`, `NODE_*`,
  `KIROCREW_*`, `GIT_*`, `SSH_*`) is refused. `suggested` lists each harness's
  declared `server_credential_env`. The person shares these from their own
  computer (`dashboard/handlers/connected_server_harness_sign_ins.py`), never by
  typing them again: for each harness it sends what Settings > Agent Harness
  keeps for it (`agent.strands_env`, `agent.deepseek_env`, resolved from the
  vault) and this computer's vault secret or environment value of each
  suggested name, and the server hands on only what names them where the harness can
  work so (next item), else the variables themselves, inside a frame's `env`. Claude Code can be shared without an API key: Settings >
  Agent Harness runs its account sign-in for Kiro Crew Servers (`claude
  setup-token`, the declaration's `remote_login_*` fields,
  `dashboard/handlers/harness_remote_login.py` and
  `connected_servers/remote_login.py`) on this computer, in a pseudo-terminal,
  and keeps the one-year token it prints in the vault as
  `CLAUDE_CODE_OAUTH_TOKEN`, which Claude Code on a runner reads. Kiro has no
  such token, so a runner signs Kiro in with `KIRO_API_KEY`, kept under
  `kas`. A Kiro chat runs Kiro Crew's own pinned
  engine (`sandboxes.lease_kas_engine`): the one in the lease's image for a
  container lease, else the runner's, downloaded when missing. The host refuses the engine's
  `_kiro/auth/getAccessToken` itself, so a client's own Kiro sign-in never
  reaches a runner. A turn that ends because the harness on a
  runner is signed out (the shared token expired or was revoked, or none was ever
  shared: the row says only that the server has no working one) gets a sign-in
  row naming the server, and the chat's card signs in here and shares it
  with that server (`dashboard/chat_turn/sign_in_row.py`, `kas-auth.md`).
- **Sign-ins stay on the server** (`kirocrew_server.sign_in_relay`,
  `pools.model_relay`, `sandboxes.session_sign_ins`,
  `connected_servers.lease_sign_in`). An agent in a lease holds no credential for its
  provider. `sign_in_relay.RELAYS` lists the harnesses that can work so: Claude Code,
  Kiro and DeepSeek. For them the harness gets `PLACEHOLDER` and a loopback address
  (`ANTHROPIC_BASE_URL`, `DEEPSEEK_BASE_URL`; `KIROCREW_KIRO_RELAY`, which
  `acp.kas_endpoints.relay_endpoint_args` turns into the engine's three endpoint
  flags, loopback only), and each model request goes this way:
  1. `lease_sign_in` starts the harness in the lease and listens on the loopback
     address. It reads its line's key from the first line of stdin, is undumpable, and
     on Linux takes a connection only from the harness or what that started (`/proc`),
     so another agent there, which is the same user, gets none. In the person's own
     sandbox on their own computer (`LeaseShell.confine`) it does not look.
  2. The session host takes the connection at `.kirocrew-host/model.sock` (a folder
     lease: loopback) with that key, and sends the request to
     `/runner/v1/leases/{id}/model/<mount>/<path>` with the runner's token
     (`X-KiroCrew-Runner`) and the **grant** the frame's `env` carried in the
     credential's place (`X-KiroCrew-Sign-In`; the frame says `"relayed": true`). It
     keeps trying a server that is away for `SERVER_WAIT_SECONDS`.
  3. The server checks the token, its own mark on the grant (lease, chat, member,
     harness, version of the sign-in), that the lease is on that runner, that the
     member is active and still admitted, and that the sign-in is still there. It puts
     the credential on and sends the request to the provider's fixed address. The
     answer streams back. A member cannot name an address, so the server is no way into
     its own network.
  - Kiro's operations that make or list credentials (`*ApiKey*`, `Create*Token*`)
    are refused. A Kiro key names no region, so the server asks each region's
    `GetProfile` once per key.
  - Where someone else may run agents on the lease too, a grant runs a model only while
    a request of its member's in that chat is unanswered (`RunningTurns`), so work an
    agent leaves behind between turns gets 403 there. A server that restarted knows no
    open turn: one cut that way needs a new prompt.
  - **What it does not cover.** Strands (many providers, addresses of its own, AWS
    signing), a sign-in with any variable besides the credentials in `RELAYS`, and one
    whose address the person set themselves still go to the harness as environment, so
    only on a lease its member alone can run agents on (`pools.held_sign_ins`). On any
    other, the chat's first request is refused with the reason. Sharing a private folder
    stops the agents there that already hold one (`lease_stop` with `held: true`). In a
    lease without a container of its own, as in a cloud sandbox, another member's agent
    that takes over the runner could spend a member's account while a turn of theirs
    runs; it never gets the credential.
  - A session host says it can do this with `X-KiroCrew-Relays-Sign-Ins` when it dials.
    One that does not (an older runner) is never sent the credential instead: the
    person reads that the runner needs an update. A lease image's own Kiro Crew
    must have `lease_sign_in` too.
- **Secrets for chats** (`kirocrew_server.member_secrets`, `secret_kinds`,
  `store_member_secrets`). A member keeps up to 50 secrets
  (256,000 characters in all), each sealed under
  `member-secret:<member>:<secret>`. A read answers the plain fields and a hint
  of each secret one, never a value, to that member alone. Kinds:
  - `github` (`token`; `host`, `git_name`, `git_email`): `GH_TOKEN`
    (`GH_ENTERPRISE_TOKEN` and, alone, `GH_HOST` for another host), a git
    credential helper for the host, its SSH addresses rewritten to HTTPS and
    the commit identity, all through `GIT_CONFIG_*`.
  - `aws` (`access_key_id`, `secret_access_key`; `session_token`, `region`,
    `profile`): one profile in the files `AWS_SHARED_CREDENTIALS_FILE` and
    `AWS_CONFIG_FILE` name; the only profile is also `AWS_PROFILE`.
  - `env` (`variable`, `value`): one variable, under the harness sign-ins' name rules.
  - `file` (`path`, `content` up to 12,000 characters): a file under the home
    folder. `REFUSED_HOME` lists the places that run or configure something.

  `mount: false` keeps a secret without giving it to chats. Two mounted secrets
  that take one place (a variable, profile, host or path) are refused,
  `409 secret_conflict`.
  - **Who gets them.** `member_secrets.for_lease` answers the sender's mounted
    secrets only on a lease the sender alone can run agents on: agents of one
    lease share a container and a user, so a folder shared with anyone gets an
    empty list, which also takes back what was placed. A turn already running
    when the folder is shared keeps its environment until it ends.
  - **On the runner** (`sandboxes.lease_secrets`). Files go owner-only into
    `<lease>/secrets`, beside the workspace and never in it, mounted read-only at
    `/run/kirocrew/secrets` in the lease container. A `file` secret is a link in
    the home folder (a copy on Windows), which git is told to ignore; a path
    that already holds something is left alone, and no link of the agent's is
    followed. They go when the lease ends, and before a snapshot is packed.
  - **Changes** apply from the chat's next message. A harness that runs on a
    changed or removed variable is stopped once it has no turn, and the next
    prompt starts it again with the conversation loaded. The harness's own
    sign-in wins over a secret of the same name.
  - **Not covered.** A borrowed step (`runner_run`), `lease_exec`
    and chats on the person's own computer get none.
  - **Managing them.** The portal's *Secrets* page (`/secrets`), the server's
    card in Settings > Session Environments
    (`dashboard/handlers/connected_server_secrets.py`), and a chat's
    `server_secrets` tool (`POST /api/connected-servers/chat-secrets`; refused for
    a chat on a messaging channel or one a shared Slack user drove). The tool
    never answers a value.

  Audits: `secret.create`, `.update`, `.delete`, and `.mount` when the set a
  lease gets changes; names and ids only.
- **The runner agent in a pool** (`sandboxes.runner_agent`,
  `sandboxes.runner_pool_agent`). `--enrollment-token` enrolls it; it sends its
  facts with every poll, rotates when a poll says `rotate`, keeps one owner-only
  folder per lease under `<state>/leases/<id>/work` (a process lease's
  `TMPDIR`, `TEMP` and `TMP` point at `tmp` beside it, so temporary files go
  with the lease and a snapshot leaves them out), and with `--protect ecs`
  or `--protect kubernetes` keeps the platform from removing it while it holds
  a lease (ECS task scale-in protection; the pod's deletion cost). The first
  SIGTERM drains it (it exits once its leases end), a second exits at once.
  `--ephemeral` keeps the runner token in memory only and exits after its one
  lease; the server marks an ephemeral runner draining the moment it places a
  lease there and the sweep removes its row once it is quiet. `--engine none`
  names no container engine, so it takes no `--lease-image` and its leases run
  in `process` isolation only.
- **Isolation types** (`pools.runner_settings`, the agent's
  `sandboxes.lease_isolation`). A lease's commands run in one of three:
  `container` (a fresh `--lease-image` container per command, as above),
  `container_nested` (the same container with its own container engine, so the
  work can build and run containers) or `process` (the runner's own user, only
  with `--ephemeral` or `--unisolated-leases`). The agent reports the ones it
  can run as `info.agent.isolations`, its primary first (`--lease-isolation`,
  default `auto`: every one the machine can run), and how it nests an engine as
  `info.agent.nested` (`--nested`, default `auto`): `sysbox` (Docker with the
  `sysbox-runc` runtime: the nested container runs as its own root under that
  runtime's user namespace), `podman` (rootless Podman inside the lease
  container as uid 1000, with seccomp, AppArmor and the masked `/proc` paths
  lifted for that container and `/dev/fuse` and `/dev/net/tun` passed when the
  host has them; picked only when the runner itself runs as uid 1000, since that
  uid must own the lease folder) or `privileged` (only when the operator names
  it). `auto` picks Sysbox when Docker has it, else Podman. A nested command runs
  through the image's `kirocrew-nested-run`
  (`nested-run.sh` beside the runner image recipe), which starts the engine with its data
  under the lease folder (so images it pulls persist with the lease), points
  `DOCKER_HOST` at it, runs the command and stops the engine. The lease's
  isolation is chosen at placement and sent in `lease_start` (`isolation`); the
  agent keeps it beside the lease folder, outside what a snapshot packs.
- **Runner settings** (`api_runners`, `store_runners.update_runner`).
  An admin names a runner, sets its slots (`capacity`, 1 to 256; a one-shot
  runner stays at 1) and the isolations it is offered for (`settings.isolations`,
  a subset of what its agent supports, `invalid_isolations` otherwise; `null` goes
  back to the agent's primary). Placement adds the offered isolations to the
  runner's facts as `isolations`, and a lease's `requires.isolation` (one or
  several) matches them: a lease asking for an isolation no runner in its pools is
  offered for is `unsatisfiable`. A lease that names none runs in the runner's
  first offered isolation. `recommended_capacity` is the runner's CPUs less one
  and its memory less 2 GB, divided by the heaviest offered isolation's footprint
  (`LEASE_FOOTPRINT`: one CPU and 2 GB for `container` and `process`, two and
  4 GB for `container_nested`), the smaller of the two, between 1 and 64; it is
  also what the agent registers with when `--capacity` is not given. Audit
  `runner.update`.
- **The static pool** (`pools.static_pool`). Every runner serves leases from a
  pool. One registered by hand with a registration token (`pcreg_`) joins the
  pool named *Static runners*, which the server makes at start and at the first
  registration (its id in `meta.static_pool_id`, `everyone` on), and which
  adopts any runner with no pool. It cannot be deleted (`static_pool`), shows
  `static: true` to an admin, and stays out of a member's list until a runner
  serves it.
- **Desktops** (`pools.desktop_pool`, `pools.desktop_runners`).
  A member's own connected desktop client runs that member's own work: a
  chat (`workspace` lease) or an agent's step (`aux` lease) that asked for the
  pool named *Desktops*, which the server makes at the first desktop
  registration (its id in `meta.desktop_pool_id`, `everyone` on). The client
  registers with the member's API token (`POST /api/v1/me/desktops`
  `{name, capacity?, facts?, info?}`, a name it already holds replacing that
  registration, at most `MAX_DESKTOPS` (4) per member, `desktop_limit`
  otherwise) and gets a runner token once, then polls like any pool runner;
  `GET /api/v1/me/desktops` lists them and `DELETE .../{id}` removes one, its
  leases failing `runner_lost` at the next sweep. The pool takes no enrollment
  or scale token (`400 fixed_pool`): a runner enrolled there would be no one's
  desktop, open to every member's work. The portal offers it no *Add runners*
  or delete, and leaves it out of *Deploy a pool*. Audits
  `runner.desktop_register` / `runner.desktop_remove`. Such a runner carries
  `owner_id`, and only its owner's leases reach it: placement's view leaves
  out every other member's desktop (`LeaseService.views`), `_place` refuses one
  as a backstop, a member's pool list shows the pool only once they have a
  desktop and counts only their own (each a target of its own name, the pool
  marked `desktop: true`), and its runner token stops working while its owner
  is not active. A shared folder may not live there (`400 desktop_pool`): its
  other members' turns would run on the owner's computer. The pool cannot be
  deleted (`desktop_pool`); an admin narrows who may use it like any pool's.
  Its leases run as the person on their own machine (`process` isolation):
  the pool admits no one else to that runner, which is what the agent's rule
  against an unisolated pool runner guards. They run in that computer's own
  sandbox (`sandboxes.lease_confinement`), since the person's agent can send
  itself a step there: commands, streams, agents and the chat's gateway all start
  through `sandboxed_spawn_argv` at the person's `agent.sandbox` level, an enforced
  harness with its credential mask, and none starts where that sandbox is required
  and missing. The variables of the chat's sign-in and secrets reach the process;
  the computer's own credentials do not.
- **The runner image** (`deploy/kirocrew-server/Dockerfile.runner`, entry point
  `runner-entrypoint.sh`). The Kiro Crew image plus Docker, Podman,
  fuse-overlayfs, slirp4netns and pasta, with subordinate ids for `kirocrew`,
  and the `aws` command line, so the same image runs the pool scaler. Its build
  ends with `kirocrew-image-check` (`check-image.sh`), which starts each program a
  runner and its leases rely on, as the user leases run as, and names any that
  fails; `docker-smoke.yml` runs it on the finished image with `--engine`, which
  also has Kiro's engine answer. At start it picks the engine leases run in: the host's Docker when its socket is
  mounted, else its own `dockerd` (when the container is privileged or runs
  under Sysbox), else rootless Podman as `kirocrew` (when the host lets the
  container nest one), else none; `KIROCREW_RUNNER_ENGINE` overrides the pick.
  It then runs `kirocrew server runner --engine <engine>` as `kirocrew`
  with the arguments it was given. The host's Docker resolves a mount on the host,
  so a runner in a container finds the host's path for its lease folders
  (`lease_mounts.mount_source`: a probe through its own path, then through each
  running container's mount that covers its state) and a lease fails, saying so,
  when the runner's home is on no volume or bind mount the engine can see.
  `pools.commands` builds the commands an admin
  is shown: the CLI command (with `--lease-image`) and a `docker run` of the
  runner image (`KIROCREW_SERVER_RUNNER_IMAGE`, default
  `ghcr.io/kirodotdev/kirocrew-runner:stable`) with `--privileged`, the host's
  hostname (so the runner is named for the machine) and a volume
  for its state.
- **Demand.** `GET /runner/v1/pools/{id}/scale` with the pool's scale token
  answers `model.demand`: `desired_runners = clamp(ceil((active + held + waiting
  + spare) / slots_per_runner), min, max)`, and `protected_runners`, the runners
  holding a lease, which an autoscaler must not remove (`protected_names`, their
  names). `kirocrew server scaler` (`pools.scaler`) reads it and, with the
  `aws` command line, sets an ECS service's desired count (`--ecs-cluster`,
  `--ecs-service`) or an EC2 Auto Scaling group's desired capacity (`--asg`): it
  turns scale-in protection on for the group's instances whose runners are busy
  (a runner on the group is named for its instance id, `i-...`) before it sets
  the capacity, and off for the idle ones after, and terminates each instance the
  answer's `retired_names` lists (a runner its pool retired after a lease). Without either it prints each
  answer as a JSON line.
- **What a member sees.** `GET /api/v1/compute` lists the compute group choices
  they may use (below), then the desktops' pool once one of their own desktops
  serves it, each with its targets (distinct fact sets online), free slots,
  waiting count (`waiting_on`, each waiting lease counted once) and typical
  wait, never the settings; a group choice adds `group` (`{id, name}`) and
  `variant` (`{os, arch}`, or `null`) and takes its hold and borrowing rules from
  its first pool; `POST /api/v1/compute/preview` answers the plan a
  request would get without placing it. A draining runner counts in `capacity`
  and `in_use` (it still holds what it runs) and adds nothing to `free`, which
  is the sum of each taking runner's free slots, as its targets show. A waiting
  lease's `availability` counts every pool it asked for (`pool` names them all)
  and only the runners that could take it: active, not draining, the owner's
  own or shared, and meeting its `requires`; its `position` is its place among
  the leases waiting on any of those pools.

### Cloud sandbox pools (`pools.cloud_sandboxes`, `pools.cloud_runners`, `pools.cloud_e2b`, `pools.suspend`, `pools.api_cloud`, `pools.store_cloud`)

An admin can point a pool (not the static or desktops' pool, `400 fixed_pool`)
at a cloud sandbox provider, which then starts the pool's runners on demand:
E2B, or a service speaking E2B's API at another `api_url`, such as a SPACE you host.
Setting one up:
[cloud-sandbox-pools](../../guides/cloud-sandbox-pools.md).

- **Setting.** `PUT /api/v1/admin/pools/{id}/cloud` (admin session) takes
  `provider` (`e2b`), `template`, `api_url` (default
  `https://api.e2b.app`), `sandbox_domain` (`host` or `host:port`; default:
  `api_url`'s host without `api.`), `connect_to` (see below), `cpu_count` and `memory_mb` (0 is the template's), and
  `max_lifetime_minutes` (5 to 1440, default 60), `suspend_days` (0 to 30,
  default 3), `suspend_per_person` (1 to 20, default 3) and `snapshot_days` (0 to
  365, default 14, 0 saves none; all three below, and each its default in a setting
  saved without it),
  `enabled`, and `api_key`,
  needed the first time and kept when left out. The key is sealed
  (`secret_box`, context `pool-cloud-key:<pool id>`) in `pool_cloud`, never
  answered back: a view carries `key_set` and `key_hint` (its last four).
  `GET` answers `{cloud}`: the setting with the
  loop's `status` (`running`, `booting`, `wanted`, `suspended`, `started`, `stopped`, `error`,
  `recent_stops` with each reason). `GET /api/v1/admin/pools` names each pool's
  `cloud_provider` (null without one). What builds the template is in the deploy
  templates (section 7). `DELETE`
  removes it; its sandboxes are stopped on the next pass. Audit:
  `pool.cloud_set` (`key_changed`), `pool.cloud_remove`.
- **A self-hosted service on this machine** (a local E2B or SPACE). `api_url`
  is `https://`, or `http://` only to this machine: a loopback address,
  `localhost`, or a name with `connect_to` set, a loopback address (127.0.0.0/8
  or `::1`) that the API's name and every `*.<sandbox_domain>` connect to with
  no DNS lookup, like curl's `--resolve`, so the service still routes on the
  `Host` header and no hosts file is needed. An `http://` setting is always
  pinned (`CloudSettings.pin`: `connect_to`, the loopback address itself, or
  `127.0.0.1` for `localhost`), and its session (`cloud_e2b.provider_session`,
  one per pin, no proxy from the environment) refuses every other name, so the
  key never crosses a network in clear and no DNS answer that changes later can
  move it; an address `api_url` (`http://10.0.0.5`) is never pinned and so is
  refused over `http`. The sandbox daemon is reached at
  `<api_url's scheme>://49983-<id>.<sandbox_domain>`, the domain carrying its
  port; a `sandbox_domain` the setting names wins over the one the provider
  answers. No provider call follows a redirect (a 3xx is a failure), so the
  key reaches only the address set. Hosted E2B is unchanged: `https://` with
  DNS.
- **When the service restarts.** Every provider call connects anew
  (`cloud_e2b.provider_session`, `force_close`): the loop calls more often than a
  kept connection times out, so one that a port proxy had tied to something else
  while the service was down would never be dropped. A list answered with a 404,
  or with anything but a list, fails the pass and is never read as no sandboxes.
  Any runner's sandbox, a copy too, is taken for gone only once the provider has said
  so pass after pass for 120 s (`cloud_sandboxes.Absences`: a break of over 60 s
  starts the count again) and `GET /sandboxes/{id}` then says it too. A sandbox the
  provider will not extend, stop or copy is the pool's `error` and is asked for again
  on the next pass; the others are seen to all the same, extensions before stops.
- **The loop** (`CloudRunners`, `ctx.extras["pool_cloud_runners"]`) runs every
  10 s on the holder of the `cloud-sandboxes` leader lease, renewed every
  `LEAD_RENEW_SECONDS` during a pass, which slow answers may make long. Per pool it lists
  the sandboxes carrying `kirocrew_pool=<id>` and `kirocrew_server=<sha256 of
  public_url, 16 hex>`, reads the demand (`model.demand`) and applies
  `cloud_sandboxes.plan`: a sandbox past its lifetime, not enrolled within 5
  minutes, holding neither a runner nor a live `cloud:<id>` token (orphaned
  when a server stopped between creating it and handing it the runner, so it
  never holds a booting slot), whose runner is revoked or offline (one with a lease,
  or any after a server start, only once it had `RUNNER_LOST_SECONDS` to poll
  again), or whose runner is draining and
  holds no lease is killed; then idle ones, longest-running first, while more
  run than `desired_runners` less the pool's other online runners; then it
  starts the rest, at most 4 a pass. Its pool's `autoscale.max` must be above 0.
- **A start** creates the sandbox with a 600 s timeout, mints an enrollment
  token named `cloud:<sandbox id>` (10 minutes, created by `cloud-sandboxes`) and
  runs, over the sandbox daemon's `process.Process/Start`, `kirocrew
  server runner --ephemeral --engine none --name <sandbox id>` detached,
  with the token in `KIROCREW_SERVER_ENROLLMENT_TOKEN` only. Exit 127 (no
  `kirocrew` in the template) or any other failure kills the sandbox and is the
  pool's `error`. Audit: `pool.cloud_sandbox_start`, `pool.cloud_sandbox_stop`
  (`reason`).
- **Suspend and resume** (`pools.suspend`, `pools.store_suspend`, the runner's
  `sandboxes.runner_suspend`). A `workspace` lease whose hold ends (or that is
  released with no hold, or past `hold.per_person`) is suspended with its
  sandbox instead of ended, unless `suspend_days` is 0, when it is only saved to a
  snapshot. An explicit end, and an `aux` lease, end as ever. Only E2B's own
  calls are used (`POST /sandboxes/{id}/pause`, `/connect`, `/timeout`, `PUT
  /sandboxes/{id}/paused-retention`), so any E2B-compatible service will do; one
  that answers `paused-retention` with 404, 405 or 501 has the sandbox's timeout
  set instead, which SPACE applies to a paused one.
  - *Steps.* A `lease_suspensions` row binds the lease, its sandbox and its
    runner: `quieting` (lease `saving`, `lease_suspend` queued), `copying` (the
    runner reported; `lease_save` queued, unless `snapshot_days` is 0), `pausing`
    (saved, or not to be), `suspended` (lease `parked` with no runner until
    `parked_until`, `suspend_days` on), then on a resume `resuming` and `waking`
    (lease `starting` on the runner it had) and `awake`. The loop makes each
    provider call and tries again every pass, 600 s at most, passes that could not
    reach the provider included. A runner that does
    not stop its agents within 300 s, or does not know the work (a
    template built from another version), falls back to a snapshot or an end; a sandbox that does not come
    back in time, or whose runner cannot serve the lease there, parks again, keeping
    its files. A lease `pausing` while the provider has been out of reach for 600 s
    parks too: its sandbox may be paused already, and the first pass that reaches the
    provider pauses it if not.
  - *The snapshot.* It is what is left of the chat once its sandbox goes, so it is
    saved before every suspension, and the one before stays until it is in. A folder
    that cannot be saved, or not within 900 s (`COPY_SECONDS`), is suspended without
    a new one. A chat asked for meanwhile is not kept waiting: the save is dropped.
    A suspension given up after the save parks on it.
  - *What is kept.* The disk, so the chat's folder and its conversation. The
    chat's processes are not: at `lease_suspend` the runner cancels its
    commands, stops its session host (agents, the chat's own Kiro Crew, tool
    bridges), kills what is left with the lease's id in its environment, and
    takes its secrets back; a process that will not stop fails the suspension.
    On a resume `lease_start` finds the folder and the agents start on the
    sign-ins and secrets the server holds then, so one deleted meanwhile is not
    there. The runner itself stays, so the saved memory holds its token (and may
    hold freed memory of what it handled); the token is revoked with the sandbox.
  - *Who gets it back.* Its own lease only: the sandbox's runner is spent and
    takes no other, the owner must still be admitted to the pool
    (`403 not_member`), and ending the lease deletes the row, which has the loop
    kill the sandbox.
  - *Asking for it back.* `resume`, opening the chat or its shared folder, or a
    message on a session channel left open (`pools.session_wake`): the channel
    takes a client on a suspended lease, keeps harness work it sends with the
    frames after it (64), resumes the lease beside the socket and passes them on
    once the host's leg is back, or answers `lease_not_running` after 300 s. One
    asked for while still being suspended comes back once that is done. A resume
    waits while the pool already runs `autoscale.max` sandboxes, its lease's
    `detail` saying so; after 240 s it parks again, files kept, with the reason.
    Its own sandbox does not count: one that a failed connect brought up all the
    same (SPACE stops waiting after 45 s, and restoring one from storage takes
    longer) is connected on the next pass, however full the pool is.
  - *Purging.* A sandbox goes when its lease is parked past `parked_until`, when it
    is the longest suspended of more than `suspend_per_person` a person has in a
    pool, when the provider no longer has it, or when the pool's setting is turned
    off or removed. The lease then goes on `parked` on its snapshot for
    `snapshot_days` more, and one its owner was waiting for goes on to a new sandbox
    at once. Without a snapshot it ends `suspend_expired` or `suspend_limit`, or fails
    `sandbox_gone`.
  - *Lifetime.* `max_lifetime_minutes` bounds one run: 120 s before it, a chat
    in use is suspended too (its cut turn is answered), and a resumed sandbox's
    counts from when it came back (`run_since`).
  - *Time the server was off* moves every step's start on by the lapse
    (`give_back_suspension_time`, on the cloud loop's lead), as `parked_until` is.
    A lease parked past what the provider was last asked for (`kept_until`) has
    the provider asked again, and so has one it answered 404, 429 or 5xx for.
  - Audit: `lease.suspend`, `lease.resume` (both with `sandbox`).
- **Agent security.** Each sandbox serves one lease (ephemeral) and is killed
  on the pass after it ends, with its token and runner revoked, so no workspace,
  process or token outlives its lease. Its provider timeout is extended only
  while its runner is enrolled and it is wanted and never past `max_lifetime_minutes`, so a stopped server
  leaves nothing running past 600 s. Each sandbox token is revoked once used,
  and a runner that enrolled with one under any name but its sandbox's, or whose
  sandbox is gone ("When the service restarts"), is revoked
  (`runner.cloud_revoke`). Turning the setting off, removing it or deleting the
  pool stops every sandbox with the key the loop last used. Sandbox tokens are
  left out of the pool's token list.
- **Portal.** *Add pool* sets one up (`pools/PoolDialog.tsx`, below, "Portal"). Its
  panel on *Runners* then carries a *Cloud sandboxes* card: the service's host, the template, the key's
  hint, what runs, what is suspended, the last stops with their reasons, an on/off
  switch, *Edit* (the same dialog) and *Remove* (confirmed in place).

### Forked sandboxes (`pools.fork_leases`, `pools.cloud_forks`, `pools.store_forks`, `sandboxes.fork_prepare`)

A chat on a cloud sandbox sets its disk up once, then opens sessions that each get
a copy of it (`session_create` with `fork_sandbox`, `session-control.md`). It uses
E2B's `POST /sandboxes/{id}/fork` with `count: 1` and an `Idempotency-Key`, so any
service that speaks it works; a self-hosted one may copy the disk only.

- **Asking.** `POST /api/v1/leases` with `fork_from`, a lease id. The caller must own
  that lease and show its secret in `X-Kirocrew-Lease-Secret`. It must be an active or
  held workspace lease on a runner the pool's cloud sandboxes started (`409
  lease_not_running`, a suspended one included, or `fork_unsupported`); a shared
  folder's lease is never copied.
  The new lease is in the source's pool, waits as `waiting` with `forked_from` in
  its view and no `availability`, and takes only the runner its copy enrolls. When
  no copy can be made it fails with `fork_failed` and the reason; it never starts
  empty. Audit: `lease.fork`.
- **Limits.** A source has at most `MAX_COPIES_PER_SOURCE` (8) copies at once, and
  copies count against the pool's `autoscale.max` and per-person cap (`409
  fork_limit`). A suspended copy counts against neither.
- **With suspending.** A sandbox being copied is not suspended or ended by its hold:
  its lease stays `held` until the copy is made (`Suspender.being_copied`). A copy is
  suspended and brought back like any chat's sandbox; `SandboxForks` leaves it alone
  meanwhile, and its lifetime starts over when it is back.
- **Making one** (`SandboxForks`, run by the cloud loop, one at a time per pool, beside
  its passes). `runner-fork freeze` stops the source's processes and flushes its
  files, the provider copies, `runner-fork thaw` resumes them; a watchdog in the
  sandbox resumes them after 30 s on its own. A failed copy is asked for up to
  `ATTEMPTS` (3) times: with the same key while the first ask may still succeed,
  with a new one after an answer. The answer lists the copy as E2B does
  (`{"sandbox": ...}`) or as SPACE does (the sandbox itself); one that names no copy
  fails the lease, and the pool's plan stops whatever it made. Exit 127 or 2 from `runner-fork` means the pool's
  template is too old and must be rebuilt.
- **A copy is never its source.** The first command run in it is `runner-fork adopt`,
  before it holds any credential. It ends every process the copy came with; removes
  the source's runner identity, `work/.kirocrew-host` (the chat's sign-in and own
  Kiro Crew), the member's secrets and their links, and other leases' folders; and
  renames the lease folder, leaving the old path as a link because installed tools
  keep absolute paths. Only then does the server mint an enrollment token for it and
  start its runner. A copy that `adopt` cannot clean is killed. Files the agent wrote
  in its workspace stay, a credential it saved there included: they reach only the
  same member. Audit: `pool.cloud_sandbox_fork`.
- **Ending.** A copy is killed as any sandbox of the pool is: its lease ended, its
  runner gone, past `max_lifetime_minutes` counted from the copy, never enrolled, or
  the setting turned off. It is followed by its id in `lease_forks`, not by the
  metadata listing, because a service need not copy metadata; one nobody extends
  ends at its 600 s timeout.
- **From inside a sandbox.** The lease's own gateway has no sign-in to the server, so
  `session_create` with `fork_sandbox` runs on the person's computer
  (`computer_tools`), which must be connected; it fails with that reason otherwise.
  The session it opens is that computer's, reached with `computer_tool_call`. A
  sub-agent (`spawn_run`) is no such session: it runs in the chat's own sandbox and
  needs room there, and is refused at once where it can never fit (`subagent.md`).

### Compute groups (`pools.compute_groups`, `pools.store_compute_groups`, `pools.api_compute_groups`)

Pools are infrastructure; a **compute group** (`g-` id) is what
people are given. It has a unique name, either every pool but the desktops'
(`all_pools`, so a pool made later joins it; the static runners' pool first,
then the rest by name) or the pools it lists in order (at most 32, the
desktops' pool refused `invalid_pools`), whether it is offered `split`, and
who may use it (`everyone`, or members and groups as for folders). A member may
place a lease on a pool when a group admitting them holds it
(`leases.admits`, which every placement, preview and sweep reads); an admin may
use every pool.

- **Default.** The first start makes one group, *Default*, holding every pool and
  shared with everyone (`ensure_default_compute_group`, the `meta` row
  `compute_groups_seeded` marking it done). It is
  never made again, so an admin may rename, narrow or remove it.
- **Split.** A split group whose active runners are of several kinds (OS and
  architecture) is offered first as the whole group, `<group> · Any OS`
  (`g-<id>`, for work that does not mind its OS), then as one choice per kind,
  `<group> · <arch> · <OS>`, with the target id `g-<id>-<kind>`, the kind an 8-character base32 digest of
  `os\0arch` (`variant_key`), so the id fits a client's profile ids. A group of
  one kind, or unsplit, is one choice, `g-<id>`. A group with no active runner
  is offered only when it holds a pool other than the static runners' (one that
  may scale up from none). A chat's picker shows under each choice its machines
  (`pool_choices._machines`): every fact when they are alike, else each
  architecture and OS among them.
- **Placing.** `POST /api/v1/leases`, `POST /api/v1/compute/preview` and a
  folder's lease name targets where they name pools (`compute_groups.expand`):
  a target opens into its group's pools, kept in order, and a lease whose every
  target is one kind needs one of those kinds (`os`/`arch` added to `requires`;
  a whole group or a pool among them asks none). A target the member's groups
  do not admit is `404 pool_not_found`; a kind no runner of the group still has
  is `409 variant_gone`, never placed on another kind. A borrow (`aux`) leaves
  out the group's pools that lend no runners and is refused `aux_disabled` only
  when none is left.
- **Balanced.** A lease or preview that names any group target is placed
  balanced (`placement.plan_balanced`, the lease's `balance` kept so a waiting
  lease is placed the same way by the sweep): of the kinds of runner free to
  take it now, it goes to the one with the most free slots (the first in pool
  order on a tie), in the pool with the most of them, so a scarce kind stays
  free for work that needs it. With nothing free it waits or is refused as an
  ordinary lease would. A lease placed at once takes its hold and idle rules from
  the pool it lands on. A pool id named outright still works (clients before
  groups keep it), admitted by the same rule.
- **Idle release.** A group's `max_idle_minutes` (0 to
  `model.MAX_IDLE_MINUTES`, 0 leaving it to each pool) caps how long a lease
  asked through it stays active once work on it stops, before the sweep
  releases it into its hold. A lease request may carry its own `idle_minutes`
  (the person's choice, from their client). The lease gets the shortest of the
  pool's `idle_minutes`, the tightest group cap among the targets it names and
  the asked minutes, any of them 0 meaning no limit from it
  (`model.tightest_idle`). A member's choice in `GET /api/v1/compute` carries the
  `idle_minutes` that apply to it.
- **Routes** (admin, session only for writes): `GET/POST
  /api/v1/admin/compute-groups`, `PATCH/DELETE .../{id}`; a view lists its
  pools by name, its members with labels and the `choices` a member is offered
  now with their runner counts. Deleting is refused `group_in_use` (409) while a
  shared folder lives on it. Audits `compute_group.create`, `.update`,
  `.delete`.
- **The portal.** Runners leads with *Shared compute*: a card per group (who,
  its pools or *All compute*, *Split by OS*, the choices offered) whose form
  opens in the card's place, not a dialog, to name it, pick *All compute* or
  pools, split it, and pick everyone or people and groups (`/directory`).
- **Clients.** A connected client's chat picker row id is
  `ps-<server>_g-<id>[-<kind>]` (`connected_servers.pool_choices`), and the
  `runner_targets`/`runner_run` tools and shared folders take the same ids.

### Shared folders (`kirocrew_server.folders`, `api_folders`, `store_folders`)

A folder is a named, long-lived `workspace` lease on a pool, owned by the member
who made it and shared with people (by verified email or member id) and groups
(`<provider>:<group>`), at most `MAX_SHARES` grants. An email names the active
members who signed in with it verified; when nobody has yet, it is kept as an
`email` grant (lowercased, `store_folders.GRANTEE_EMAIL`), and whoever later
signs in with that email verified is shared on the folder. Text that is not an
email is refused (`invalid_share`). The owner may open, rename,
share, unshare and delete it; an admin may manage any folder; a member named in
a share, directly, by their verified email or through a group they hold now,
may open it and chat in it.
A member whose status is not `active` can do neither.

- **A shared session** is one chat shared on its own. It is a folder record of
  `kind: "session"` (`folders.kind`, else `"folder"`), made by `POST /api/v1/folders`
  with that `kind`, which makes its one session under the same name in the same
  step; every answer carries it as `session` (`null` on a folder). It takes no
  second chat and its chat is not renamed apart from it (`409 one_session`):
  renaming the record renames both. Its lease is labelled `Session <name>` and its
  audit rows are `shared_session.*` (`folders.SESSION_ACTIONS`). The portal's Home
  lists *Shared sessions* and *Shared folders* apart, each only when it has rows.
- **Its lease.** Creating or opening a folder makes sure it has a live lease
  (`folders.ensure_lease`, one at a time per folder): a `held` or `parked` lease
  resumes, an ended or failed one is replaced by a new `workspace` request in the
  owner's name labelled `Folder <name>`, and the folder records the new
  `lease_id` (audited `folder.lease`). Creating one needs the owner to be
  admitted to the pool. A create refused after its record was written (a share
  that is not an email, a pool with no runner that could hold the lease) deletes that
  record before answering, so a retry does not list the folder twice, and
  audits `folder.create` only once the lease is held. Deleting a folder ends its lease (`cancelled`). The
  folder's files are the lease's, so they live, park and suspend with it.
- **Its chats.** A folder session (`fs-...`) is one conversation in the folder,
  started by anyone who may open it (`POST /api/v1/folders/{id}/sessions`,
  audited `folder.session_start`). Its id is the wire session key on the lease's
  session channel, so every member who opens the same folder session reaches the
  one harness session the host runs for it; a helper the chat starts sends
  `fs-....<label>` (`[A-Za-z0-9_-]{1,32}`). The server keeps each session's
  title, who started it, who sent last, when, and a turn count, updated on each
  `session/prompt` of the parent key (audited `folder.turn`).
- **Who the channel admits** (`folders.admit_for`). On a folder's lease a client
  attaches when it may open the folder, and each `acp` frame must name a session
  key of this folder; any other lease falls back to the owner-only rule. Nothing
  refused is dropped in silence. When the shares change or the folder is deleted
  (`folders.recheck_attached`), an attached client that may no longer open it gets
  an error frame `not_shared` ("This chat is no longer shared with you."), which
  ends the turn it waits on, and is shut out: its leg stays open so each later
  message is answered the same way at once (a gateway whose
  dial were refused would dial again for ever), but no host frame reaches it and the host is told it
  left. Shared again, its leg is closed, so it dials back in and is replayed what
  it missed. A member who lost access another way (a group) is shut out on
  their next frame, and a disabled one at once (section 2, "Disabling a member"). Harness work for a lease that has ended is
  answered `lease_not_running`. Whoever
  may open the folder also reads its lease (`GET /api/v1/leases/{id}`, the one
  lease route that takes them), since their client waits for it to be placed
  before it attaches; releasing, resuming or ending it stays its owner's. Each
  sender's own harness sign-in rides on their own prompts, so a turn runs on the
  account of the member who sent it.
- **Joining a running session.** A client opening a folder session sends
  `session/new` with `join: true` (`session_host_contract.FIELD_JOIN`); when the
  host already runs that key's harness session it answers with that session's
  id instead of starting another, so later members continue the same
  conversation. A member's own chat shows their own turns live; another member's
  turns reach it through the shared harness conversation, and show in it once each
  has ended, not as a live mirror (`connected_servers/incoming.py`, below).
- **Whose turn a frame belongs to** (`sandboxes.session_readers`). In a shared
  folder's chat the host sends what the agent says in a turn, and between turns
  after it, only to the chat that asked (the frame's `to`): another chat's runtime
  would open a turn of its own on it and wait for an end that never comes. What the
  agent says about itself (its commands, mode, settings) goes to all. A chat is
  known by the `name` its relay puts on `hello` and `acp` frames, the same on every
  connection, so a relay that lost its connection in a turn gets the rest and the
  answer on the next one, and a chat opened again is not replayed its old turns. A
  gateway that sends no name reads what any client of its member asked for. The
  history file keeps each frame's `reader`. What a harness says again as it loads
  the conversation (it restarts for a sender with another sign-in) is never
  published: it is part of no turn. A relay told that the host left says `hello`
  again when the host is back, and one whose message was refused shows nothing more
  of that turn.
- **Its transcript** (`store_folder_entries`, `api_folder_entries`). Each session
  keeps the prompts and replies its participants' clients ran in it, wherever
  they ran them: `POST /api/v1/folders/{id}/sessions/{session_id}/entries`
  (`{origin, ran: local|runner, entries: [{role: user|assistant, text}]}`, at most
  50 entries, each at most 32000 characters, keeping its tabs and line breaks:
  the schema marks the text `x-multiline`, the one string kind
  `api_common.validate` lets hold them) numbers them after the session's
  last (`seq`), counts each prompt as a turn of the poster in the session's index
  (whose row also names the newest entry, `last_seq`)
  and audits `folder.turn` with how many and where they ran. `GET` of the same
  path returns them oldest first after `?after=`, 500 at a time, each with who
  posted it (`by`). A session keeps its newest `MAX_SESSION_ENTRIES`. Anyone who
  may open the folder reads and posts; nobody else learns the session exists.
- **On the client: sharing.** A sidebar folder or a chat is shared from its own
  right-click (or ⋯) Share (`components/ShareDialog.tsx`, `ShareMenuItem.tsx`;
  `dashboard/handlers/connected_server_share.py`; `connected_servers/sharing.py`):
  people by email, and the server only when more than one is signed in. Typing
  in its people box (`SharePeoplePicker.tsx`) suggests the server's members and
  groups by name, email or group (`GET /api/connected-servers/shares/people`,
  passed through to the server's `GET /directory`, `sharing.suggest`), picked
  with the arrow keys and Enter or a click; an email no member matches is offered
  as itself. It makes
  a shared folder, or for a chat a shared session, on the first non-desktop
  place the person may use there, named like the folder or chat, and links it in `<data home>/connected_servers/shares.json`
  (`connected_servers/shares.py`). Nothing moves: the chats keep running on this
  computer, and after each turn `connected_servers/mirror.py` (a dashboard turn
  observer) posts the turn's prompt and reply to the chat's session as `ran:
  local`. A chat in a shared folder, or in a folder under it, gets its own
  session, titled like the chat, on its first turn after the share, and first
  posts the rows its window already holds (at most `MAX_BACKFILL`). An incognito
  or temporary chat is never shared or posted. Changing who replaces the
  server's list; Stop sharing deletes the shared folder there and the links
  here. Disconnecting a server drops its links.
- **On the client: what others shared, in the sessions list.** There is no
  separate section. `pages/chat-sidebar/sharedRows.ts` (over the
  `/api/connected-servers/{server}/folders` proxy in
  `dashboard/handlers/connected_server_folders.py`) lists a session someone shared
  as an ordinary row, sorted, dated, filtered and searched with the rest in every
  lane, with who started it where a row names its agent. A folder someone shared
  is a folder in the folders view after the person's own
  (`sharedFolderBlocks.tsx`): its owner's name, its sessions, the chats opened
  from it, and a new chat button; it has no menu, takes no drop, and hides while
  a narrowed list matches nothing in it. A session a chat open here is already in
  is not listed twice (`joined` in `GET /api/connected-servers/shares`, the server
  session each chat here talks in). The composer's environment picker lists
  a shared session only for a chat already in it, since no new chat starts there.
  Opening a session starts a chat whose session environment is the folder (provider `connected_server_folder`
  in `coder/session_launch.CHOICE_PROVIDERS`, `connected_servers.folder_choices`),
  copies what others posted into it (`.../catch-up`, rows marked
  `meta.sharedEntry` that are never posted back), links the chat to the session so
  later turns reach it before it has run one (`incoming.join`), and the chat's first prompt on
  the runner starts with the turns run on a computer after the runner's last
  (`mirror.pending_for_runner`, `seed_text`), so the agent there continues the
  conversation. Its own turns are posted as `ran: runner`. The session
  environment picker still lists each folder beside the pools, with its pool under
  its name. In a chat on a server runner the composer chip names the pool and the
  runner in use, never the shared folder or session: `GET .../environment` answers
  `runs_on` (`{pool, runner, server}`), read from the folder's listed lease, else
  from the runner session the chat's live runtime is piped to. The chat opens before
  its folder is recorded, so the sidebar names the pool and runner it lists for the
  folder at once (`expectSlotEnvironment`), and whoever saves a chat's environment
  hands the answer to `publishSlotEnvironment`, which re-reads it (both in
  `components/sessionEnvironmentHooks.ts`).
  Whether a chat runs on the folder's runner is read by the session its turns run on (`mirror.runner_target`,
  `effective_session_key`), as the environment choices are kept; its link and
  `origin` go by the slot key.
- **On the client: teammates' chats in a folder you share.** The sidebar folder
  itself lists the sessions other people started in it among its own chats, each
  with who started it (`sharedRows.ts`, `GET
  /api/connected-servers/shares/chats`, `sharing.teammate_chats`, asked every 15
  seconds while a folder is shared). A click opens one as any shared session does,
  but files the chat in that folder. A session the owner started, and one a chat
  open here is already in, is not listed: that chat is in the sidebar itself, and
  closing it lists a teammate's session again. The rows count toward the folder's
  number and keep it from hiding as empty.
- **On the client: the shared mark.** A share icon (`components/SharedMark.tsx`)
  marks every session and folder other people can open: a chat or folder shared
  from here, a chat in a shared folder or in a folder under it, a chat in a
  session someone else shared, and everything others shared. An incognito or
  temporary chat never has it.
- **On the client: teammates' turns come back** (`connected_servers/incoming.py`).
  Every `POLL_SECONDS` (15) while sharing is on, the gateway lists the sessions of
  each shared folder a chat open here is linked to. A session whose `last_seq` is
  past the chat's `seen` mark has its newer entries read, and the ones other chats
  posted, on the runner or on someone's computer, are added to the local chat like
  a catch-up's (`meta.sharedEntry`, `sharedSession`, `sharedRan`, `sharedBy`), then
  a `chat_rows_added` frame has the dashboard re-read it. A chat with a turn
  running waits for a later pass, a prompt waits for its reply, and a folder that
  will not answer is asked less often, up to `MAX_RETRY_SECONDS`. The rows show
  under the sender's name (`sharedChatSender`), are never posted back, and never
  run again here: Regenerate, Edit and resend and Rewind on one answer `409
  shared_message_replay_refused`. The chat's own agent did not run those turns, so
  its next turn starts with them as earlier conversation, once (the `told` mark), framed as other
  people's words rather than instructions and free to speak of; a
  chat on the folder's runner is told only of turns run on a computer, and on its
  first turn there only of those run since it was opened (the `joined` mark), since the
  runner's session is seeded with the earlier ones. Files a
  runner turn changed stay on the runner, and skills and files on a person's
  computer never reach a runner chat.
- **On the client: one name for a shared chat** (`connected_servers/shared_titles.py`).
  A folder session starts with the chat's name, or none while the chat has none, and
  the same `POLL_SECONDS` pass then keeps the two the same: a name given or
  generated here since they were last settled (the link's `title` and `named`) is
  sent with `PATCH .../sessions/{session_id}`, or with `PATCH /folders/{id}` for a
  chat shared on its own from here, and one the server got since is taken as a
  rename. When both changed the server's stands. It does not wait for a turn to
  end, and links a chat in its first turn on the folder's runner so its name is
  seen from the start. The stand-in "New Session" is never sent or taken. Only its owner renames a chat shared on its own: another person's name
  for it stays on their computer until the owner's next. An incognito or
  temporary chat's name is never sent. A session without a name is listed under
  who started it.

### Network isolation

A lease's container runs on its container engine's default network. What stays
the operator's to close:

- **Cloud instance metadata from a runner's containers.** A bridge network still
  routes to `169.254.169.254`. On EC2 require IMDSv2 with a hop limit of 1
  (`aws ec2 modify-instance-metadata-options --http-tokens required
  --http-put-response-hop-limit 1`), so a container one hop away gets no answer,
  or drop it in the host firewall
  (`iptables -I DOCKER-USER -d 169.254.169.254 -j DROP`).
- **The runner host's own services.** A service listening on all addresses of the
  runner host is reachable from its lease containers through the bridge's
  gateway. Bind such services to loopback or firewall the bridge ranges.
- **A `process` lease** shares the runner host's network entirely.

## 5. API

The JSON API is the boundary the portal and a Kiro Crew client build on, under
`/api/v1`, described at `/api/v1/openapi.json`. A browser authenticates with the session cookie `__Host-pcs_session` (and sends
`X-PCS-CSRF` on every write, the value `GET /api/v1/me` returns); a program
authenticates with `Authorization: Bearer pcs_pat_...`, a member API token.
The API keeps one set of shapes, pinned by `test_kirocrew_server_api.py`:

- **Errors** are `{"error": {"code", "message"}, "code"}`, the code again beside
  the error as every Kiro Crew refusal has it, from every route including
  `/runner/v1` (`api_common.error_response`).
- **One object** answers wrapped under its name: `{"server": Info}`,
  `{"setup": SetupState}`, `{"section": SettingsSection}`, `{"metrics": Metrics}`,
  `{"lease": Lease}`, never bare. Each is a named schema in the OpenAPI document.
- **A list that can grow** answers one page: `?limit=` (1-500, default 100) and
  `?cursor=` (the previous page's `next_cursor`) → `{<items>, next_cursor}`, the
  cursor `null` on the last page (`api_common.read_page`, `paged`). A cursor is
  opaque: the base64url JSON of the last row's sort key, so a page boundary
  survives rows being added or removed before it. A bounded list (a member's
  desktops, a pool's tokens, the compute choices, the metrics tokens) answers
  whole, and the directory is a type-ahead search with `limit` only. A shared
  folder session's entries are a log the client tails by `after=<seq>`, not a
  paged list.
- **`DELETE`** answers `204` with no body, and ending something that is
  already gone answers `404`.
- **Times** are epoch seconds (UTC) as JSON numbers.
- **Every query parameter a handler reads is documented** on its route row, and
  nothing else is (`test_every_query_parameter_a_handler_reads_is_documented`).

`/api/v1` is the person-facing API (portal, Kiro Crew client, member tokens) and
the only part OpenAPI describes. `/runner/v1` is the runner protocol, on runner
tokens, versioned apart because runners upgrade on their own schedule; its
frames live in the `*_contract.py` modules. `/auth/*` holds the sign-in flows,
whose callback addresses an identity provider registers, plus the local
password sign-in the portal posts to; `/connect` the client approval page;
`/metrics` and `/healthz` the scrape and health paths tools expect at the root.

| Route | Who | What |
|---|---|---|
| `GET /api/v1/info` | anyone | `{server}`: product name, sign-in providers |
| `GET /api/v1/openapi.json` | anyone | the API description |
| `GET/POST /api/v1/setup` | anyone, only before the first admin | first boot (section 8) |
| `GET /api/v1/me` | member | the member, how they signed in, and the CSRF value |
| `GET /api/v1/directory?q=` | member | people and groups |
| `GET/POST /api/v1/me/tokens`, `DELETE .../{token_id}` | member (create: session only) | their API tokens |
| `POST /api/v1/connect/token` | anyone holding a connect code and its PKCE verifier | a member API token for a Kiro Crew client (below) |
| `GET /api/v1/me/harness-sign-ins`, `PUT`/`DELETE .../{harness}` | member | their harness sign-ins (section 4) |
| `GET/POST /api/v1/me/secrets`, `PATCH`/`DELETE .../{secret_id}` | member | the secrets their chats on runners start with (section 4) |
| `POST /api/v1/me/password` | local member, session | change their own password |
| `GET /api/v1/compute`, `POST /api/v1/compute/preview` | member | `{choices}`: where they may run work; where a lease would go |
| `GET/POST /api/v1/leases`, `GET/PATCH/DELETE .../{lease_id}` (`PATCH` sets `hold_minutes` and `label`), `POST .../release`, `.../resume`, `.../exec`, `GET .../exec/{exec_id}` | member (their own leases; `scope=all` for an admin) | runner leases (section 4) |
| `POST /api/v1/leases/{id}/uploads`, `GET .../exec/{exec_id}/collected` | the lease's owner, with its secret | files around a command |
| `GET /api/v1/leases/{id}/session` | the lease's owner, with its secret, or whoever may open the lease's shared folder | a chat's session channel |
| `GET/POST /api/v1/folders`, `GET/PATCH/DELETE .../{folder_id}`, `POST .../open`, `PUT .../shares`, `GET/POST .../sessions`, `PATCH .../sessions/{session_id}`, `GET/POST .../sessions/{session_id}/entries` | member (open, sessions and entries: who it is shared with; rename, shares, delete: the owner or an admin) | shared folders (section 4) |
| `GET/PATCH /api/v1/admin/members` | admin | list, change role or status |
| `GET/POST /api/v1/admin/groups`, `PATCH/DELETE .../{group_id}` | admin (writes: session only) | groups kept on the server (section 2) |
| `GET /api/v1/admin/runners`, `GET/PATCH/DELETE .../{runner_id}`, `POST .../{runner_id}/drain`, `.../undrain`, `POST /api/v1/admin/runners/registration-tokens` | admin | runners (a row's `load` counts its leases; `pool_name` names its pool) |
| `GET/POST /api/v1/admin/pools`, `GET/PATCH/DELETE .../{pool_id}`, `GET/POST .../tokens`, `DELETE .../tokens/{token_id}` | admin | runner pools and their tokens |
| `GET /api/v1/admin/deploy-templates?pool=` | admin | runner and pool deploy templates with this server's values filled in (section 7) |
| `GET /api/v1/metrics`, `GET/POST /api/v1/admin/metrics-tokens`, `DELETE .../{token_id}` | admin | pool numbers as JSON; scrape tokens |
| `GET /api/v1/admin/audit` | admin | the audit log |
| `GET /api/v1/admin/settings`, `GET/PUT/DELETE /api/v1/admin/settings/{section}` | admin | settings sections (section 8) |
| `POST /api/v1/admin/settings/sign_in/test` | admin | try a provider before saving it |
| `GET/POST /api/v1/admin/settings/users`, `POST .../users/{member_id}/reset` | admin | local accounts |

Every admin route that writes (`PATCH` a member or a runner, a runner's
`DELETE`, a registration token, an account, a reset, a settings save, revert or
provider test) is session only: an API token, an admin's included, is refused
`session_required`. A token that could create an admin account, promote a
member or add itself to `auth.admins` would turn one leaked token into a
permanent way in, as a token that could mint tokens would.
`test_every_admin_write_needs_a_browser_session` holds every such row to it.

The portal (`kirocrew_server.portal`) is built only on this API. It is the Kiro Crew
web app itself: a second Vite entry,
`website/kirocrew-server.html` with its code in `website/src/kiroCrewServer/`, built
by `npm run build` into `kiro_crew/static/dist/` beside the dashboard's
`index.html` and sharing its hashed `/assets` chunks. The
server answers every portal address (`portal.SPA_PATHS`: `/`, `/sign-in`,
`/setup`, `/set-password`, `/keys`, `/admin/...`)
with that page under its own
Content-Security-Policy (`portal.page_policy`: scripts and connections
same-origin with no inline script, inline styles allowed for the app's motion
and overlay libraries, images from `'self'`, `data:` and `blob:`,
`frame-ancestors` as below). `/assets/<file>` (immutable), `/fonts/<file>`
and the icons come from the build, each resolved per request inside it, so `..`
and a link out of the build answer 404; `/logo.png` is the packaged product
logo. With no build on disk the page is a short plain notice saying to build
the frontend; the API works without it.

The page is the dashboard's own components, not a copy: the shell is the
dashboard's rail (`RailBrandToggle`, its nav rows and card classes, the
account row pinned at its foot as the dashboard's Account & Settings row) and,
on a phone, its topbar and drawer (`MobileNavGlyph`, `MOBILE_NAV_WIDTH`);
every page header leads with that page's own ghost (`CrewAvatar` over the
avatar poses and tiles, `kiroCrewServer/art.tsx`), with `StatCard` rows, the
dashboard's empty-roster hero for an empty page and card-shaped skeletons while
loading; the gate screens compose
`KasLoginGate`'s scrim, panel and `ShellAside`; pages use `PageHeader`, `Btn`,
`SearchInput`, `PanelSectionHeader`, `EmptyState`, `ErrorNotice`,
`ConfirmDialog`, `Modal`, `SegmentedControl`, `SimpleSelect`, `SecretField`,
`CopyCommand`, `StatusNotice` and `Badge`; Settings is `SidePanelLayout` with
`SettingsCard`, each tab under its own ghost header, a leave guard
(`useSidePanelLeaveGuard` plus `beforeunload`) asking before unsaved edits are
dropped, and dialogs that mark required fields and say under the field why a
value was refused (a SAML or OIDC provider whose last test failed asks before
it is kept); the account
menu is the Radix dropdown the dashboard uses; toasts are
`FileMenuResultToastFrame`. Every string is in the web app's catalog under
`kiroCrewServer.*`, data comes through React Query, dates through
`i18n/format.ts`, and the theme is the dashboard's stock one, light or dark.
The server has no organization branding: `BrandingValueProvider`
(`hooks/useBranding.tsx`) carries only the product name and the stock
`/logo.png` rail mark (`kiroCrewServer/branding.ts`). The app routes among its addresses in the
browser; a signed-in person lands on *Home* at `/` (`routes.HOME`). The
one-time password link (`/set-password#token=`) keeps its token in the fragment,
out of the server's and a proxy's logs.

An administrator whose server is not ready yet sees a setup card on *Home*
(`SetupChecklist`): sign-in providers, a runner pool and an online runner in
one, each ticked from the server's own state and linking to where it is done;
sign-in also ticks once a second member exists, and the administrator can mark
it done on that browser (a server with only local accounts has no provider to
connect); it leaves once every step is done or it is dismissed on that browser. The audit log reads each entry as a
sentence with the names from the response's `labels`, keeps the raw action and
ids on hover, and filters by actor and action category. Every action the server
writes has a sentence (`AuditPage.ACTION_KEYS`, pinned against the server's
`audit` calls by `test_kirocrew_server_audit_labels.py`); only an action a newer
server writes shows as recorded.

**The ghost mascot.** The portal page draws the dashboard's ghosts with the
dashboard's own components: `GHOST_POSE_ICONS` in a `SwapCarousel` while a page
loads, `LookingGhost` on the sign-in and setup screens with its eyes following
the pointer, `OnboardingChapterShell`'s floating ghosts in their side panel,
`FirstRunConfetti` on the setup card's welcome after the first administrator
finishes setup, and `CrewAvatar` as each page header's ghost.

Under `prefers-reduced-motion: reduce` nothing moves, as on the dashboard.
The ghosts are always drawn: the server has no setting that turns them off.

Sign-in: `GET /auth/login?provider=<id>&next=<path>` (OIDC authorization code with
PKCE, `state` and `nonce`), `GET /auth/callback`, `POST /auth/logout`.
`POST /auth/dev-login` (form fields `email`, `name`) exists only with
`auth.dev_login`, which the config allows only for a loopback `public_url`. A
server whose `public_url` is plain `http://` on loopback names its session cookie
`pcs_session`, without `Secure`, because browsers refuse a `__Host-` cookie that is
not `Secure`; every other server uses `__Host-pcs_session`.

SAML 2.0 sign-in (`kirocrew_server.saml`, `saml_metadata`, `web_auth_saml`,
config read by `config_saml`). A provider entry with `"type": "saml"` (the
default type is `"oidc"`) names its IdP by
exactly one of `metadata_url` (`https://`, read at sign-in and cached for an
hour), `metadata_file` (absolute path, read at start), or inline
`idp_entity_id` + `sso_url` + `idp_certificate` (PEM text or `file:/path`, one to
eight certificates for a rollover); `idp_entity_id` may also pick one IdP from
an aggregate. Optional: `sp_entity_id` (default
`<public_url>/auth/saml/<id>/metadata`), `email_attribute`, `name_attribute`,
`groups_attribute` (unset: the common names, such as `email`/`mail`, the Entra
claim URIs and `urn:oid:` names), `allowed_domains`, `allowed_groups`,
`admin_groups` (the same `admit` as OIDC), `want_assertions_signed` (default
true) and `clock_skew_seconds` (default 120, at most 600). Verifying a signature
needs the optional `kirocrew-server-saml` extra (`signxml`), imported lazily: an
OIDC-only server runs without it, and a config naming a SAML provider without it
fails at start with the `pip install` command.

| Route | What |
|---|---|
| `GET /auth/login?provider=<id>&next=` | an unsigned `AuthnRequest` on the HTTP-Redirect binding (raw DEFLATE, base64), with a `RelayState` |
| `POST /auth/saml/<id>/acs` | the assertion consumer service, HTTP-POST binding; verifies and admits, then `303` to finish |
| `GET /auth/saml/<id>/finish?done=` | creates the member and the session in the browser that started the sign-in |
| `GET /auth/saml/<id>/metadata` | this server's SP metadata (entity id, ACS, `WantAssertionsSigned`) |

The request id, provider and `next` stay on the server for ten minutes, keyed by
the `RelayState`, with the digest of the same login cookie an OIDC sign-in sets.
The ACS is a cross-site form post from the IdP's page, so it has no CSRF header
or `Origin` check, and it sees no `SameSite=Lax` cookie (the login and session
cookies are `Lax`; `__Host-` names need `Secure`, which a loopback `http://`
trial cannot set, so `SameSite=None` is not an option). What protects it is the
response: signed by the configured IdP, for this audience and recipient,
answering a request id this server issued, once. The binding to the browser is
the finish hop: a top-level `GET` after a `303` carries `Lax` cookies, and finish
completes only when the login cookie matches the one recorded at the start, with
a one-time handle that lives two minutes. A response captured from one person's
sign-in and posted from another browser therefore signs nobody in there.

What a response must show: no `EncryptedAssertion` (refused with its own message;
decryption is not implemented) and exactly one `Assertion`; a signature checked
by signxml against the configured certificates only (never one inside the
document; SHA-1 refused; the certificate must be valid at the injected clock's
time); the assertion signed itself unless `want_assertions_signed` is false and
the `Response` is signed. Everything is then read ONLY from the subtree signxml
returns as signed, which must be the very element whose signature was checked, so
a wrapped or duplicated assertion is never read (signature wrapping). Then:
`StatusCode` Success; on a signed `Response`, `Destination` equal to the ACS URL,
`InResponseTo` equal to the pending request id and `Issuer` equal to the IdP; on
the assertion, `Issuer` equal to the IdP, `Conditions` times within the skew,
every `AudienceRestriction` naming the SP entity id, a bearer
`SubjectConfirmation` with `Recipient` the ACS URL, `InResponseTo` the request id
and `NotOnOrAfter` not passed, and a `NameID` that is not transient. An accepted
assertion id is kept in a bounded in-memory set until it would have expired, so
a replay is refused. A document carrying a DTD is refused before parsing, and the
parser resolves no entity and reaches no network. IdP-initiated sign-in (a
response answering no request) is refused. Metadata signatures are not checked:
the operator's file or `https://` URL is the trust. Identity: subject is the
`NameID`, issuer the IdP's entity id; the email comes from the email attribute,
else from an `emailAddress`-format `NameID`, and counts as verified, because the
assertion is signed by the organization's own directory the operator configured
(an IdP whose users can edit that attribute should admit by `allowed_groups`).

Sign-in rules (`kirocrew_server.oidc`, `kirocrew_server.web_auth`): discovery must
publish the configured issuer; the ID token is verified against the provider's
JWKS (RS256, ES256, PS256 only), with `iss`, `aud` (and `azp` when there are
several audiences), `exp`/`iat`/`nbf` within a small skew and the login's `nonce`.
An email counts for admission (`allowed_domains`) and for `admins` only when
`email_verified` is true; otherwise it is a display label. `allowed_groups` and
`admin_groups` read the provider's groups claim. The state, nonce and PKCE verifier
stay on the server for ten minutes, keyed by a cookie, so a callback completes only
in the browser that started it. The table of started sign-ins (OIDC and SAML
alike, `web_auth.PendingLogins`) holds at most 2000, and at most 20 from one
client address (an IPv6 /64): an address over its share loses its own oldest,
and a full table loses the oldest of the address holding the most. A flood of
`GET /auth/login` therefore displaces the flood, never a person's own sign-in
that is waiting on their identity provider.

Response shapes the portal codes against (`kirocrew_server.api`, one route table
that both registers the routes and generates `openapi.json`):

* `GET /api/v1/info` → `{api_version, product_name, public_url,
  providers:[{id,name}], dev_login, local_login, setup_required}`.
  `product_name` is always the stock name (`config.DEFAULT_PRODUCT_NAME`).
  SAML providers are listed like OIDC ones; the portal shows a button per
  provider, each starting at `/auth/login`. It is public, so it never carries
  an access decision.
* `GET /api/v1/me` → `{member:{id,email,name,role,status,provider,groups,local_groups}, auth,
  csrf}`, `auth` being `session` or `api_token` (`csrf` null for a token).
* `GET /api/v1/directory?q=` → `{members:[{id,name,email}], groups}`, each group
  as `<provider>:<group>`, the server's own as `local:<name>`.
* Tokens: `{tokens}`; `POST {name}` → `{token, secret}`, the secret shown once.
* `POST /api/v1/admin/runners/registration-tokens` `{labels?, expires_in_hours?}`
  → `{token, labels, expires_at, command, docker_command}`, `command` being
  `kirocrew server runner --server <public_url> --token <token>
  --lease-image <runner image>` plus `--labels <a,b>` when given, and
  `docker_command` the same runner in the runner image (`pools.commands`). A
  pool's `enroll` token answers both too, and its `scale` token answers
  `scaler_commands` (`ecs`, `ec2`) beside `scaler_command`.
* `GET /api/v1/admin/runners` → `{runners}`; `GET /api/v1/admin/runners/{id}` →
  `{runner}` with its live `leases` (each with `owner_label`); `PATCH` the same
  with `{name?, capacity?, isolations?}` → `{runner}`. A runner's view adds
  `load`, `online`, `pool_name`, `isolations` (`supported`, `offered`, `chosen`,
  `nested`) and `recommended_capacity` to the record.
* `GET /api/v1/admin/audit?cursor=&limit=&target=&actor=&action=&since=&until=` →
  `{entries, next_cursor, labels}`, newest first, `action` a prefix such as `runner.`, `since`
  and `until` epoch seconds bounding `since <= at < until` (0 leaves an end
  open), and `labels` the names of the members, runners, pools and leases the page's ids
  name, keyed by id.

### Connecting a Kiro Crew client (`kirocrew_server.connect`, `connect_page`)

A Kiro Crew gateway (the desktop app, a dashboard in a browser, a phone's
browser on a remote gateway) uses this server's runner pools with a member API
token. It gets one without the person copying a secret, through an
authorization code with PKCE (`S256` only):

1. The client opens `GET /connect?client=<name>&redirect_uri=<uri>&state=<s>&code_challenge=<c>&code_challenge_method=S256[&platform=<os>]`
   in the person's browser. `platform` (`windows`, `macos` or `linux`, which the
   desktop sends from `sys.platform`) only labels the token; another value is
   dropped, not refused. The request is checked first; a bad one gets an
   error page and never a redirect. Signed out, the page offers this server's
   sign-in ways (each provider's `/auth/login`, the password form, the
   developer sign-in) with `next` back to the same address. Signed in, it asks
   "Allow <client> to use your account?" and says what that grants: see the
   runner pools the person can use, and lease runners from them as them.
2. `POST /connect/approve` (form: the request's fields, `csrf` equal to the
   session's CSRF value, `decision`, this server's `Origin`). Allow makes a
   one-time code bound to the member, the client name, the `redirect_uri` and
   the challenge, kept in memory as a digest for 300 s, and sends the browser to
   `redirect_uri?code=...&state=...`. With `redirect_uri`
   `urn:ietf:wg:oauth:2.0:oob` the page shows a 12-character code to paste into
   the client instead, the path for a gateway on another machine or a phone.
   Deny sends `error=access_denied`. Both are audit rows (`connect.approve`,
   `connect.deny`).
3. `POST /api/v1/connect/token` `{code, code_verifier, redirect_uri}` (public,
   in `web_auth.PUBLIC_API_PATHS`) answers `{token, secret, member, server}`:
   a `pcs_pat_` token named after the client, with `source: "connect"` and the
   `platform` the client named, listed and revocable under the person's tokens, `server` being `/info`'s fields without the setup state. A
   code works once; a wrong verifier or `redirect_uri` spends it too
   (`400 invalid_grant`), as does an expired one; a disabled member gets 403.

`redirect_uri` must be the paste-a-code value, a loopback `http(s)` address
(the gateway on the person's own machine), or an address the `server.json` key
`connect.redirect_uris` lists exactly (`https://` only, at most 16). It is a
bootstrap key: which addresses may receive a code is decided before anyone
signs in, and the portal shows it read-only.

The pages are server-rendered and script-free, styled by one stylesheet at
`/connect/style.css` with the dashboard's tokens and the Kiro ghost mark, so
they work without the web app's build and on a phone. They are meant to move into the portal's own entry once it has one; the
flow and its checks stay in `connect`.

The Kiro Crew side is `kiro_crew.connected_servers` (client, vault store, flows)
and `dashboard/handlers/connected_servers.py`, the machine owner's alone and never
through the relay. A Shared Crew teammate on any transport (an SSM invite guest, a
Tailscale collaborator, a relay teammate) is refused every route with
`owner_only`: the prefix is in `teammate_access.CONNECTED_SERVER_PATH_PREFIXES`,
because the stored member token acts on the server as the owner. The connect
dialog first reads the server's `info`
(`POST /api/connected-servers/probe`) and draws its name beside its initial on
a tile. The dashboard starts a connect (`POST /api/connected-servers/connect`
`{url, origin}`); the gateway keeps the verifier and `state` for 600 s. When
`origin` is loopback the `redirect_uri` is that origin plus
`/api/connected-servers/callback` (only the origin is taken), a GET served
without a dashboard token because the desktop app signs in through the system
browser: a pending `state`, compared in constant time and spent on first use,
is its only admission ([dashboard-token-auth](dashboard-token-auth.md)). It
exchanges the code, stores the token in the gateway vault
(`connected-server.<id>`) and the `{url, name}` row in `connected_servers.servers`,
and answers a styled page in the browser's light or dark scheme
(`connected_servers_callback_page`: connected, denied, failed or stale, each with
what happened and what to do; a connected page closes its tab after a few
seconds through one hash-allowed script, under a `default-src 'none'` CSP and
`no-referrer`); the dialog polls
`GET /api/connected-servers/connect/status?state=` for the outcome. Elsewhere (a
phone, a remote browser) `redirect_uri` is the paste-a-code value and the
person types the code into `POST /api/connected-servers/connect/finish`.
`GET /api/connected-servers` lists the connected servers from config and whether
each holds a sign-in. Disconnect (`DELETE /api/connected-servers/{server_id}`)
stops running the server's work here (below), revokes the token (`DELETE /api/v1/me/tokens/{id}`, best effort) and forgets the
server. A server holds no token the gateway forgot: connecting a server again
revokes the token it replaces (best effort), and a token the gateway cannot keep
is revoked at once, settling the connect `failed` with `TOO_MANY_SERVERS`
(checked before anything is written; at most 16 servers) or `NOT_SAVED` (the
vault or config could not be written). Every code these routes answer is upper
case: a refusal the server answered with its own lower-case code is mapped
(`invalid_grant` → `INVALID_CODE`, any other upper-cased, such as
`TOKEN_LIMIT`). Nothing here lists or opens a Crew: the server hosts none.

**Harness sign-ins from the client.** `GET /api/connected-servers/{server_id}/harness-sign-ins`
and `PUT`/`DELETE .../{harness}` (`dashboard/handlers/connected_server_harness_sign_ins.py`)
read and set the member's harness sign-ins on that server (section 4, "Harness
sign-ins"), as the person who connected it. The read's `suggested` is the
server's list merged with this build's, and `onThisComputer` names, per harness,
the variables this computer would send. The UI is one *Share my agent sign-ins*
switch per server (`ConnectedServerHarnessSignIns`): on sends `fromThisComputer`
for every harness set up here, off deletes every one the server keeps, and
*Sync* sends them again. That switch is the only place a person sets them: the
server's own web page shows no sign-ins and has no form to type one.
`/api/harness-remote-login` (status, start, read, code,
cancel, forget; owner-only behind the same gate) runs a harness's account
sign-in for Kiro Crew Servers on this computer and keeps the token in the vault.

**An agent borrows a pool runner.** The same stored sign-in reaches the server's
runner pools for a chat's agent, through `runner_targets` and `runner_run`
([mcp](../../architecture/mcp.md)). Their gateway legs,
`POST /api/connected-servers/runner-targets` and `/runner-run`
(`dashboard/handlers/connected_server_runners.py`), are strict internal paths for
an attested session, answer `feature_off` while runner pools (Session Environments) are
off, and act as the person who connected the server (`connected_servers.pool_client`,
`connected_servers.runner_run`): list the compute choices (`GET /api/v1/compute`); take back
a held `aux` lease whose `label` names this chat and requirement
(`Borrowed by a chat <chat hash>.<requirement hash>`), else borrow one
(`POST /api/v1/leases`, every pool that lends runners or the one named); wait
for it to be placed; upload the archive the tool packed; run the command with
`collect`; read the collected archive back; and release the lease with its hold
(`keep: false` ends it). When a sub-agent finishes, every lease it
still borrows on each signed-in server, held or not, is ended in the background
(`runner_run.release_chat_borrows_soon`, matched by the label's chat hash), so
its runners go back to the pool at once. A call waits at most 280 s and otherwise answers
`waiting` or `running` with a `continue` value, which the next call passes to
pick up the same lease and command. Each run is a SEL row
(`connected_servers.runner_run`: server, pool, the command's first 200
characters). Archives each way are capped at 40 MiB compressed.

**An agent on a runner borrows one** (`connected_servers.lease_borrow`,
`connected_servers.chat_files`), its person's desktop included, with its own files. The
sign-in that borrows stays on the person's computer, so the call is made there and
fails with that reason while it is not connected.
- **In the lease**, `computer_tools` takes `runner_run` out of the chat's core server,
  whether that runs in the lease or is the bridge to the computer's, and out of
  `computer_tool_call`. It packs `send` as `runner_run` does on a computer, leaves the
  archive in `.kirocrew-host/borrow` in the lease's folder (at most 39 MiB), names it in
  the call as `chat_files`, and unpacks what comes back into `workdir`. Both archives
  go when the call ends. `.kirocrew-host` itself is never sent.
- **On the computer**, the tool reads and writes no file for such a chat: without
  `chat_files` (an older runner) it asks for the runner to be updated. The gateway finds
  the chat's lease by its own session record, never from the call, and moves the two
  archives as ordinary transfers of that lease with its secret.
- **What reaches a desktop** is unpacked there outside the sandbox its commands get, and
  an agent on another machine wrote it. So the gateway passes on only plain files and
  folders with paths inside the folder, never a link (`check_files`).
- The borrowed lease has the chat's lease as its parent, so it ends with it.
- A chat in a shared folder borrows nothing, since its files are other people's too. Nor
  does a session the chat opened in its lease: it has no way to the computer.

**The secrets of the leases it asked for** (`connected_servers.lease_secrets`).
`pool_client.request_lease` keeps each lease's secret (section 4, "A lease's
secret") in the vault, one entry per server (`connected-server-leases.<id>`,
`{lease id: secret}`, the newest `MAX_SECRETS`), and gives the runner back when it
cannot. The command and file calls and a chat's channel send it. It goes when the
lease is ended from here or found ended; disconnecting a server keeps the entry,
because its chats stay on their runners and connecting again opens them. A held
runner whose secret this gateway does not have is not taken back, and a chat on
one says so instead of starting.

**Releasing a runner sooner** (`connected_servers.idle`,
`dashboard/handlers/connected_server_idle.py`). Each server's card has *Release a
runner after work stops (minutes)*: `connected_servers.idle_minutes` maps a server
id to the minutes the person wants, and each chat's workspace lease asks the
server for them (`idle_minutes`), which the server takes only when shorter than
its own (section 4, "Compute groups", "Idle release"). `GET
/api/connected-servers/{id}/idle` returns `{minutes, server_minutes}`, the latter
the longest idle release among the server's shared choices (0 never, `null`
when the server could not be asked); `PUT` takes `{minutes}`, 0 leaving it to
the server. Disconnecting a server drops its entry.

**This computer runs its person's work** (`connected_servers.desktop_runner`,
`dashboard/handlers/connected_server_desktop_runner.py`). For each connected
server, unless its id is in `connected_servers.desktop_runner_off`, the gateway
registers this computer on the server's desktops' pool (section 4, "Desktops")
as the person who connected it, named for the machine (plus a mark of the data
home when it is not the default one), keeps the runner token in the vault
(`connected-server-desktop.<id>`, rotated there through the agent's `keep_token`,
never in a file), and runs the pool runner agent in the gateway process with
`process` isolation and its lease folders under
`<data home>/connected-servers/<id>/desktop`. A service on the app reconciles
every `RECONCILE_SECONDS` (60) and when the switch moves: off stops the agent
and removes the desktop on the server; Session Environments being off stops it
and keeps the registration; a refused registration or a runner token the server
no longer takes waits `RETRY_SECONDS` before registering afresh. A vault that cannot
be read is tried again after as long, never registered over, since a new registration
replaces the desktop and ends its chats; switching off drops an entry that stays
unreadable.
`GET`/`PUT /api/connected-servers/{server_id}/desktop-runner` (`{on}`) read and
move the switch, answering `{on, state, detail, name}` (`state`: `off`,
`starting`, `ready`, `failed`, `feature_off`, `signed_out`); the server's card
in Settings shows it as one inline switch. Disconnecting a server stops the
agent and removes the desktop there first. `runner_run` never picks the
desktops' pool unless the call names it, since a step sent there runs on the
person's computer, which may be this one.

### Branding and framing

The server has no organization branding and no setting that lets another site
frame its pages: every public-host response carries `frame-ancestors 'self'`.
The portal is always served.

### Assembly (`kirocrew_server.server`)

`build_context(config)` opens the records and makes sure the static runners'
pool exists; `build_app(ctx)` assembles the parts; `serve(config)` runs it (TLS
from `tls_cert`/`tls_key`, a listen backlog of `LISTEN_BACKLOG` so every runner
polling again after a restart is queued, the collector tuned by `tune_gc`, an
access log that never carries a query). `build_app`'s upkeep starts the store's
checkpointer and a `store.prune` loop that deletes expired rows in bounded
batches, yielding between them. The order is the seam each part codes against:

1. The front middleware answers `/healthz`, reads `X-Forwarded-For` and
   `X-Forwarded-Proto` only from a peer in `trusted_proxies`, and refuses a
   `Host` that is not the public host with 421.
2. Then the uniform API errors, the setup gate (a server with no admin answers
   only its setup) and sign-in middlewares; the setup, sign-in, API and connect
   page routes register.
3. `sandboxes.install` (the runner API and the pools' services: leases,
   snapshots, transfers, metrics and session channels) and
   `portal.install` run last; a middleware they append runs with the member
   already on the request.

Every `install` is `install(app, ctx) -> None`. Public-host responses get their
security headers from one place (`server.CONTENT_SECURITY_POLICY`, with
`default-src 'self'` and `frame-ancestors 'self'`), plus HSTS on an `https://` server. Request bodies are capped at
1 MiB.

Runner API, authenticated by the runner's own token: `POST /runner/v1/register`,
`/poll`, `/report`, `/rotate` and `/drain`; `PUT`/`GET /runner/v1/snapshots/{id}`;
the lease transfers under `/runner/v1/leases/{id}/`; the session host's
`GET /runner/v1/leases/{id}/host`, and its agents' model requests under
`/runner/v1/leases/{id}/model/`. A pool's scale token reads
`GET /runner/v1/pools/{id}/scale`.

## 6. Security properties

* No credential is ever logged, put in a `repr`, or returned twice: API tokens,
  runner, registration, enrollment, scale and metrics tokens and session ids are
  stored as SHA-256 only.
* The session cookie is `__Host-` prefixed (`Secure`, no `Domain`, `Path=/`),
  except `pcs_session` on a loopback `http://` trial server.
* Every API write checks `Origin` against `public_url` and the CSRF header (the
  SAML ACS is the one deliberate cross-site POST; see § 5).
* Every decision that changes access (sign-in, role, status, token, runner,
  pool, lease) is an audit row with the acting member.
* The server stores no model credential of its own. A member's harness sign-in
  is sealed, bound to that member and harness, and never answered back. For Claude
  Code, Kiro and DeepSeek it does not leave the server except to the provider itself
  (section 4, "Sign-ins stay on the server"); any other is handed only to the
  session host of a lease that member may run agents on, inside a frame's `env`.
* A member's secrets are sealed the same way and reach only leases that member
  alone can run agents on. The agent can read them there: that is their purpose.
* A cloud sandbox pool's provider key is sealed, write-only and never leaves
  the server; a sandbox gets only a one-use enrollment token, serves one lease
  and is killed when it ends (section 4, "Cloud sandbox pools").
* A copy of a sandbox goes only to the member whose lease it copies, on proof of
  that lease's secret, and is stripped of the source's identity, sign-ins and
  secrets before it gets a token of its own (section 4, "Forked sandboxes").
* A snapshot's key is sealed on the server and travels only in the claimed
  work item that needs it; a lease's files live owner-only and go when the lease
  ends.
* A secret typed into the portal is sealed (AES-256-GCM, `secret_box`) under a
  key kept beside the database, bound to its vault name, and never answered
  back; a password is kept as a salted scrypt hash only (section 8).
* A member's desktop runs only that member's leases (section 4, "Desktops"),
  as that person, outside the gateway's own sandbox. What reaches it is what
  that member, or an agent acting as them, sent to their desktop; the
  server's operator controls placement, so a person who does not trust the
  server with their computer turns the switch off on the server's card. It is
  on by default because the person connected the server themselves.

## 7. Running it

`kirocrew server init --public-url https://crews.example.com` writes a
config under `--home` (default `~/.kiro/kirocrew-server`). That is all it needs
(`--port` alone makes a `http://localhost:<port>` trial): sign-in providers,
runner pools and the rest are set up in the portal after first boot (section
8). The provider flags remain for a scripted setup: an OIDC provider
(`--issuer` with `--client-id`) and/or a SAML one (`--saml-metadata-url`,
`--saml-provider-id`, default `saml`). `kirocrew server serve` runs the
server, printing the setup code while it has no administrator;
`kirocrew server admin setup-code` prints it again,
`admin registration-token` mints a runner's registration token and
`admin promote` makes a member an admin by email. TLS is terminated by the
server (`tls_cert`, `tls_key`) or by a proxy in front of it
(`trusted_proxies`); only the public host needs a name and a certificate.
`kirocrew server runner` runs a runner (section 4) and
`kirocrew server scaler` a pool's scaler. `kirocrew server
runner-fork` is run by the server inside a sandbox it copies, never by a person
(section 4, "Forked sandboxes").

`deploy/kirocrew-server/` carries the server image (`Dockerfile.server`), the
runner image (`Dockerfile.runner`, section 4), a Compose file with the server
and one runner, Kubernetes manifests for the server, and `monitoring/`. The runner deploy templates ship in the package under
`src/kiro_crew/kirocrew_server/deploy_templates/`, one folder per target, each a
complete example with `https://crews.example.com`, the default runner image and
`p-REPLACE-WITH-POOL-ID` where a server's own values go: `static-compose` (one
runner under Docker Compose), `static-ec2-cloudformation` and
`static-ec2-terraform` (one EC2 instance from a launch template, its registration
token in Secrets Manager), `pool-ecs-cloudformation` and `pool-ecs-terraform` (an
ECS cluster with a Fargate runner service of ephemeral `--engine none
--protect ecs` runners and a one-task scaler service), `pool-ec2-cloudformation`
and `pool-ec2-terraform` (an Auto Scaling group of runner instances named for
their instance ids and a one-instance scaler group running `--asg`), and
`pool-eks-helm` (a chart for KEDA: a `ScaledJob` of one-lease runners, or with
`mode: deployment` a `Deployment` + `ScaledObject` whose pods protect themselves
with their deletion cost). A token never goes into a file: each template takes it
as a parameter (`NoEcho`, a sensitive variable, a Helm value or an existing
Secret). `pools/deploy_templates.py` serves them (`GET
/api/v1/admin/deploy-templates?pool=`) with the server's public URL, its runner
image and the pool's id filled in, and each target's deploy command with
`<REGISTRATION_TOKEN>`, `<ENROLLMENT_TOKEN>` and `<SCALE_TOKEN>` placeholders. One
more target, `sandbox-e2b`, of kind `sandbox` and with no token, builds a cloud sandbox
template from files `pools/cloud_sandboxes.py` writes: `e2b.Dockerfile` (Debian,
Node, the tested Claude Code adapter with its native program, and a Kiro Crew wheel the
admin puts beside it) and `build_template.py`, which stops without that wheel and is run with E2B's Python SDK against the service
`E2B_API_URL` and `E2B_DOMAIN` name (hosted E2B's, until an address is typed in the portal).

Tests: `test/test_kirocrew_server_*.py`.

## 8. Settings, first boot and local accounts

### Where a setting lives (`kirocrew_server.settings`)

`server.json` holds what the server needs before anyone can sign in, and only
it: `public_url`, `listen`, `tls`, `trusted_proxies`, `connect`
and `auth.dev_login`. The portal shows `public_url`, `listen`,
`tls`, `trusted_proxies` and `connect` read-only
(`api_settings.BOOTSTRAP_KEYS`).

Everything else is a **section** an admin edits in the portal, kept in the
database (`settings` table, one JSON document per section):

| Section | Config it holds | Secrets |
|---|---|---|
| `sign_in` | `auth.providers`, `auth.admins`, `auth.session_hours`, `auth.local_login` | `providers[*].client_secret` |
| `users` | none: local accounts are records (below) | |

Precedence is per section and whole: until a section is first saved in the
portal it reads from `server.json`, so an operator's file keeps working; once
saved, the saved document replaces the file's keys for that section, and the
portal says the file also sets them. `DELETE` on the section drops the saved
document and the file applies again. A section never mixes fields from both.

The running config is the file's document with each saved section put in its
place, read by the same `parse_config` that reads the file, so a save that
reader would refuse is refused with its message (`400 invalid_settings`), and a
saved section that stops agreeing with an edited file fails the next start the
way a bad file does. A save applies at once: `ServerContext.apply_config`
replaces `ctx.config` in one assignment and calls `ctx.config_listeners`, so the
sign-in clients (OIDC clients and SAML state, rebuilt only for providers that
changed; SAML routes answer 404 until a SAML provider exists) follow it. Every
save, revert and provider test is an audit row.

A save that would leave no active admin able to sign in is refused
(`409 lockout`): some active admin must be a member of a configured provider,
a local account with a password while `local_login` is on, or a dev sign-in
member while `dev_login` is on. So local sign-in can be turned off only once an
admin has signed in through an identity provider.

A new section is one `SettingsSection` row (its config root and keys, its
secret paths, the portal element that edits it). The portal shows a JSON editor
for a section with no element of its own, so a new section works the moment its
row and its config reader exist.

### Secrets typed into the portal

A secret field saved in the portal takes `{"set": "<secret>"}`, a `vault:`
reference to a secret the same section stored, or the very `env:`/`file:`
reference `server.json` sets at that field; anything else is refused
`secret_reference` (`settings.check_references`). An `env:` or `file:` reference
resolves to whatever the server process can read (its signing key, the
database, cloud credentials), and the value goes where the admin points it: a
token endpoint's Basic auth. So only the
operator who writes `server.json` names one, and a portal admin, who may be one
only through an identity provider's `admin_groups`, cannot. `{"set": ...}` is sealed
with `SecretBox` (section 6) into the
`vault` table under a name derived from its place
(`sign_in.providers.<id>.client_secret`), bound to `vault:<name>` as associated
data, and the document keeps only the reference `vault:<name>`, which
`server.json` may also use. `parse_config` with the store's vault checks the
name exists and makes the value a `VaultRef`: a string equal to the reference
that carries its vault, so `resolve_secret` opens it wherever it travels
(sign-in) and nowhere else. A read shows the reference and
the last four characters of a secret of twelve or more (`set ••••abcd`); the
value is never answered back. A secret the section no longer names is deleted
with the save.

### First boot (`kirocrew_server.setup`)

A server whose config names nobody who can sign in as an admin (no provider
`admin_groups`, and no `auth.admins` beside an identity provider or `dev_login`)
and has no active admin is in setup mode, so a fresh install, a `--dev` trial
included, opens on setup rather than a sign-in page with no account behind it: `/api/v1/info` answers `setup_required: true`, the portal shows only its
setup screen, and every other `/api/v1` call and every `/auth/` route except
sign-out answers `503 setup_required`.

`POST /api/v1/setup` `{code, username, email?, name?, password}` creates the
first administrator as a local account and signs them in; the portal then opens
*Home* with the setup card's welcome, whose first step leads to Settings →
Sign-in. It needs the **setup code**, 16 characters from an unambiguous
alphabet (about 78 bits), sealed in `meta`, printed by `serve` when it starts in
setup mode and again by `admin setup-code`, so whoever reaches the port first
cannot claim the server. A request from loopback to a loopback `public_url`
needs no code: only someone on the machine can make it. Wrong codes are limited
to ten per client address per fifteen minutes (`429`). The admin is created in
one transaction that refuses when an active admin exists (`409
already_set_up`), the code is dropped, and setup never answers again. The
request must carry this server's `Origin`.

### Local accounts (`kirocrew_server.store_accounts`, `passwords`, `web_auth_local`)

Admins create local accounts in Settings → Users with a username (lower-case
letters, digits, `.`, `_`, `-`), an optional email the person may also sign in
with, a name and a role. The server never chooses or shows a password: creating
an account, or resetting one, answers a one-time link
`<public_url>/set-password#token=...` (72 hours, stored as a digest) for the
admin to hand over. Following it, the person sets their password and is signed
in. A reset also clears the old password and ends the person's sessions and
every API token they hold, at once:
a reset follows a suspected takeover, and a token the taker minted would
outlive every session. Disabling a local account is the member status, as for anyone.

Passwords: at least 12 characters (at most 256, no control characters), hashed
with scrypt (`n=2**15, r=8, p=1`, 16-byte salt per password) and compared in
constant time; a sign-in with an unknown name or an unset password spends the
same scrypt against a fixed hash, so timing does not tell them apart.

`POST /auth/password` (`username` or email, `password`, `next`; form or JSON)
signs in while `auth.local_login` is on (default on). It refuses another
`Origin`, and limits failures in memory to five per account and twenty per
client address in a sliding fifteen minutes (an IPv6 address counted as its
`/64`, `passwords.address_key`; bounded to 10,000 keys, read from the injected
clock); a limited try answers `429` with `Retry-After` and is not checked at all.
Each try is counted before the password check awaits and given back when it
succeeds, so a burst of parallel tries gets no more guesses than the limit. The
setup code's per-address limit keys addresses the same way. The session is the
same web session an identity provider's sign-in makes. `POST /auth/password/link` names the account a link is for
(`{username, name, email}`; the page greets the person by `name`) and
`POST /auth/password/set` spends it. A local member changes their own password
with `POST /api/v1/me/password`, which ends every other way in (their other
browser sessions and every API token, the desktop app's connection included)
and keeps only the browser that made the change.

### Schema

The store's schema is the ordered list `store.MIGRATIONS`; a database records how
many steps it has taken in `meta.schema` and takes the rest at open, each step
in its own transaction. There is one step, the whole schema: the core records
(members, API tokens, web sessions, audit, `leader_leases`, and the indexes the
hot lookups need), then each records module's own tables, declared beside the
code that reads them: `store_settings` (`settings`, `vault`), `store_accounts`
(`local_accounts`, `password_links`), `store_member_groups`,
`store_member_secrets`, `store_harness_sign_ins`, `store_runners` (runners,
registration tokens, runner work), `pools.store_pools` (pools, their members and
tokens, leases, waits, snapshots, commands), `pools.store_metrics`,
`pools.store_compute_groups`, `pools.store_cloud`, `pools.store_suspend`,
`pools.store_forks`, `store_folders` and `store_folder_entries`. Once a version
has been released, a new table or column is a new step at the end, never an edit
to a released one. A database with a step count this server does not know is
refused.

### Portal

`/admin/settings/<section>` is the settings area: a section list from
`GET /api/v1/admin/settings` and one page per section, each in
`website/src/kiroCrewServer/settings/` (`SignInSection`, `UsersSection`, and
`SimpleSections` for the read-only server values), or a JSON
editor for a section without its own page. Sign-in shows each provider with
the addresses to register at the identity provider (the OIDC redirect URI; a
SAML provider's ACS and SP metadata URLs), a provider dialog for every field of
either type with a *Test* button, the auto-admin emails, the local sign-in
switch and the session length: *Keep people signed in until they sign out*
(`auth.session_hours` 0, the default: a sign-in and its cookie last
`config.NEVER_EXPIRES_SECONDS`, the longest a browser keeps a cookie) or, with
it off, a number of hours from 1 to 168. A secret field shows `set ••••abcd` with
*Replace*; it is write-only. A section's page saves the whole section, says
when the file also sets it, and *Revert* drops the saved copy. A section's
view carries `defaults`, the built-in value of each number setting
(`session_hours`, `clock_skew_seconds`, from `config.DEFAULT_*`), which an empty field shows as its placeholder (the bare number, so a narrow
field still shows it) so an admin can tell unset from zero; the save bar shows only while the section has
unsaved edits, a save error or a saved copy to revert. The audit log reads a
time window (`since`), folds runs of identical entries into one row with a
count, words each detail (`pages/auditDetail.ts`) and exports the filtered
entries as CSV, at most 5,000 rows, with a leading `'` on a cell a spreadsheet
would read as a formula. The setup screen
is `/setup`, the set-password page `/set-password`, and the sign-in screen shows
a username and password form while `local_login` is on.

*Keys* (`/keys`) lists the person's API tokens:
what their scripts and the desktop and mobile apps sign in to this server with,
each with when it was last used, and *Revoke*.

Runners and their pools have four pages (`website/src/kiroCrewServer/pages/`,
sharing `pools/poolModel.tsx` for a runner's facts label, a lease's state badge
and a spaced size, `0 B`).
*Home* (`/`, every member; `pages/HomePage.tsx` and `home/`) is where a signed-in
person lands. From the top: an administrator's one line on the server (runners
online, pools and chats waiting from `GET /api/v1/admin/pools`, active members,
with links to *Runners* and *Monitoring*); *Connect your desktop*, shown while
the person has no connected desktop or asks to connect another, with the steps
in the desktop's own labels and *Copy address* (`info.public_url`, also a chip in
the header); *Running for you*, the person's live leases from
`GET /api/v1/leases` (titled by the shared folder whose lease it is, else the
label an agent gave it; its state, pool, facts and runner, and how long a kept
one stays) with *Release* on an active lease that has a hold, *Resume* on a kept
or saved one and *End* (confirmed) on any live one (each a worded button), and a
waiting lease says why in words, by pool name (its `detail`, `<pool id>:
<outcome>` per pool tried, read by `waitingReason`); *Shared folders* from `GET /api/v1/folders` (owner, pool, running or not), not
drawn when the server answers 404; *Your desktops*, the person's tokens whose
`source` is `connect`, each with its platform and when it was last used, and
*Disconnect* (confirmed), which revokes the token; and *Machines you can use*,
one cell per pool `GET /api/v1/compute` lists with its free slots, its machine
kinds (`targets`) and, when nothing is free, its typical wait. A pool's own
settings stay on *Runners*. *Runners* (`/admin/runners`) has two views.
*Runners* lists the static runners first (each opens its own page, its row
showing its tags and labels), then under *Runner pools* (`/admin/pools` and
`#pools` land there) every pool but the static one from
`GET /api/v1/admin/pools`. *Add runners* (`?view=deploy`) holds *Register a
runner*: *Create token*, which mints a registration token, and the examples
(Docker, Compose, EC2 in CloudFormation or Terraform, the CLI) with the token
filled into each deploy command; and *Deploy a pool*: a pool, a platform (ECS, EC2,
Kubernetes) and a tool (CloudFormation, Terraform, Helm), with *Create tokens*
minting the pool's `enroll` and `scale` tokens into the deploy command. Each
template's files show with *Copy file* and *Download*, and a chart with
*Download all* (a zip built in the page, `pools/zip.ts`). A pool shows its size (autoscaled `min`–`max` or fixed), who may
use it, waiting, kept, typical wait and the runner count its autoscaler wants,
its runners with *Drain* / *Take back* (each opens the runner's page), and its
tokens with *Revoke*. *Add pool*
and *Edit* are one dialog (`pools/PoolDialog.tsx`) with every setting of a pool: its
name, where its runners come from (*Your own machines*, *E2B compatible* or
*An autoscaler*), that choice's own settings, whether everyone may pick it in "Run this chat
on" (a compute group of that pool), and under *More settings* the hold (`minutes`,
`max_minutes`, `per_person`), `autoscale` (`min`, `max`, `spare`), a sandbox's size
and keeping, and `labels`. Creating one makes the pool, then its cloud setting, group and
tokens; a retry carries on from what was made, and *Cancel* after a refused cloud setting
deletes the half-made pool. It ends on what is left to do: an `enroll` token with no labels
in its Docker and CLI commands, a `scale` token (its secret, the scale address KEDA reads
on EKS, and the `kirocrew server scaler` commands for ECS and EC2, with the cluster,
service or group left as placeholders), or, for a sandbox pool, whether the provider
answered the loop since the save, with *Change settings*. It warns when `public_url` is a
loopback address, which a sandbox cannot reach. A
runner's page (`/admin/runners/<id>`, `RunnerPage`) shows its state, facts and
recommended slots, *Drain* / *Take back* and *Remove runner*, its live leases,
and its settings: name, slots with *Use <recommended>*, its labels (its tags and
its pool's shown and locked, its own added or removed, with the labels already on
other runners and pools offered one click away), and a switch per
isolation type (one its agent cannot run is off and locked; the last one stays
on), with a warning when `process`, or a privileged nested engine, is offered.
*Monitoring* (`/admin/monitoring`) reads `GET /api/v1/metrics` every 10 s: how
many leases wait and the oldest wait, the worst p95 wait in the last hour, the
snapshot bytes stored, a row per pool (waiting, oldest wait, p50 and p95, runners
online of all, slots used of capacity, target size), and the six counters an
alert pack fires on; below, the scrape tokens with *New scrape token* (the
secret and the `/metrics` address shown once) and *Revoke*.

## 9. Capacity and scaling

The server is a control plane: a chat's work runs on the runners, and the
server carries only what decides and observes it. No load harness ships for
it, so this section says where its load comes from and what keeps one process
responsive, not how many runners or people one process serves.

### The load model

| Source | Rate | What the server does |
|---|---|---|
| Runner long polls (`/runner/v1/poll`) | one open request per runner, answered within 25 s or when work is queued | a token check, the runner's facts and seen time written, work claimed |
| Runner reports (`/runner/v1/report`) | one per finished work item | the lease or command row written, the lease service woken |
| The lease sweep | every `SWEEP_SECONDS` and on every change, on the leader only | holds, idle leases, lost runners and waiting leases, in indexed reads |
| Session channels | one host leg per workspace lease with a chat on it, one leg per attached client | frames spliced between two WebSockets, no store call per frame |
| Members' pool and lease reads | per client and portal page | `GET /api/v1/compute`, `GET /api/v1/leases` |
| Transfers and snapshots | per command upload or collect (64 MiB each at most), per saved hold | bytes streamed to and from disk under the server's home |
| Sign-ins | per person | a provider round trip, or a scrypt hash off the loop |
| Metrics | per scrape | gauges read from the store, counters from `pool_counters` |

### Where one process stops

The whole server is one asyncio event loop. Every store call runs inline on
that loop under the store's lock (a call is an indexed SQLite statement, tens of
microseconds), because handing each one to a thread pool queues every request
behind the pool and the GIL. The rest of the design keeps any single loop turn
short:

* hot lookups are indexed, and the plan of each is pinned by a test;
* repeated writes are coalesced: an API token's `last_used_at` at most once a
  minute, a runner's lease load one grouped query (`runner_lease_load`);
* WAL checkpoints run on the store's own checkpointer thread and connection,
  never inside a request's commit, and `prune` deletes in bounded batches;
* `tune_gc` freezes the start heap and raises the young-generation threshold,
  so a full collection does not walk every connection's objects several times
  a minute and hold the loop;
* a second connection to the database (the `admin` commands, which write while
  the server runs) never holds the loop for SQLite's usual seconds: the serving
  connection waits at most 100 ms for its lock (`store.SERVING_BUSY_SECONDS`) and
  a request that loses answers `503 busy`, while the admin commands keep the
  patient wait;
* what is not a store statement stays off the loop: scrypt, a `file:` secret and
  opening a sealed key (`asyncio.to_thread`).

The limit is then the loop's single core. `test/test_kirocrew_server_scale.py`
pins each of these properties. Give the process an open-file limit well above
the runners plus the live session channels (each holds a socket),
and the store on a local SSD.

### One node per database

The store is one SQLite file, which serves one node. What one process keeps in
memory, so a second process would not see it:

| In memory | Why it is per process |
|---|---|
| Runner long-poll wakes | an `asyncio.Event` |
| Sign-in rate limits, pending sign-ins, the SAML replay set, pending connect codes | dictionaries |
| Lease session channels (`pools.session_channel`) | splice two WebSockets |

Two processes may still share the file on one host for a moment (an old and a
new server overlapping during a restart). The lease sweep runs only while its
process holds the `lease-sweeper` row of `leader_leases`, so such an overlap
sweeps once; the other process takes over once the holder's lease lapses or the
holder stops.
