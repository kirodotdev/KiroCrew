# Dev Fleet Module

## Overview

Dev Fleet is a builtin App Store app (`kiro_crew/apps/builtins/dev_fleet/`) for
managing Kiro Crew feature worktrees (git worktrees of the main repo) and their isolated
pod test instances. It runs as a managed app backend SUBPROCESS: an aiohttp server on the
backend-assigned port, reached only through the gateway proxy. Every proxied request
carries an HMAC signature (`X-KiroCrew-Proxy: <ts>:<hmac>` over
`<ts>:<METHOD>:<path>[?q]:<sha256(body)>`, +/-60s window) verified fail-closed by the
backend's middleware; the shared secret reaches the backend as `KIROCREW_PROXY_SECRET` at spawn (the gateway keeps it outside the app folder).
Gateway session auth (token/cookie) gates the proxy entrance as with all builtin apps.

## Responsibilities

1. **Worktree discovery** — enumerates git worktrees via `git worktree list --porcelain`,
   dropping records git flags `prunable` (checkout directory deleted without a
   `git worktree prune`); the primary checkout is never dropped, since it anchors `is_main`.
   git never flags a LOCKED record `prunable`, so discovery marks a locked record `missing`
   when the `.git` its record points to does not exist (the test git applies to an unlocked
   one, a stat on the executor) and drops it too: otherwise it stays a ghost row whose every
   git read fails on every refresh. That git runs in the agent sandbox, which masks the whole
   scratch root, so a worktree under any session's `$KIROCREW_SCRATCH` also reads as
   `prunable` (or `missing`, when locked) and is dropped. A name lookup that
   finds nothing else (`repository._find_worktree`, behind `pod_up` / `pod_status` /
   `pod_restart` / `pod_down`) checks for that case (`scratch_worktrees`) and answers with the
   scratch path and the commands that recreate it under `<repo>/.worktrees/`, instead of
   `worktree not found`: `test -d <path>` first, since the name match spans every session's
   scratch and only the owning session can see the tree (on a missing path `git worktree
   remove` exits 0 and drops the owner's record, dirty or not), then, for a locked
   record, `git worktree unlock` (`worktree remove` refuses a locked tree), then
   `git worktree remove` (which refuses uncommitted work), then
   `git worktree add` on the same branch; a detached tree first gets a branch named after
   it (`git switch -c`), so a commit made after the refusal is not orphaned by the remove. Not
   `git worktree move`: in an agent's sandboxed shell the scratch dir is its own mount,
   so the move fails with `Invalid cross-device link`
2. **Pod integration** — spin up/down/restart isolated pod instances per worktree
3. **Pull+Build sync** — pull the resolved base branch and rebuild (venv + frontend dist)
4. **Prune** — safely remove merged/empty worktrees with PR-shipped verification
5. **Rebase** — rebase feature branches onto the resolved base branch with conflict
   detection + abort (refused while that base is a guess — see Base Branch Resolution)
6. **GitHub PR status** — TTL-cached, batched `gh` queries for merge state
7. **Make Live** — repoint the live gateway at another worktree via a
   live-target pointer file (the installed unit file is never edited)

## Backend component boundaries

`server.py` is the composition facade: it registers the unchanged HTTP routes,
coordinates startup and shutdown, and owns the process entry point. The implementation
behind that facade is split by state and lifecycle ownership:

- `runtime.py` owns command security, toolchain resolution, run descriptors, active
  subprocesses, and shutdown admission.
- `repository.py` owns `MAIN_REPO`, repository discovery and validation, git/worktree
  access, and dirty-state inspection.
- `live.py` is what Dev Fleet knows about the live gateway. The cutover, its pointer,
  its lock and latch, the lease registry and the restart backends are core's
  (`kiro_crew/gateway_cutover/`, `service/gateway_backends.py`, app-kit-platform.md
  §52), and Dev Fleet calls none of them: the page makes the cutover on core's
  `POST /api/gateway/live-target/cutover`, whose target check is the gateway's own, and
  restarts the gateway through the dashboard's `POST /api/restart`. `live.py` holds the
  backend's own pointer provider (`install_pointer_provider`, `pointer_state`, read
  through core's `GET /api/gateway/live-target`), the live and staged paths taken from
  it (`_live_worktree_path`, `_staged_target_resolved`), the gateway's service as that
  read reports it (`_gateway_service_reason`, `_gateway_start_id`), the backend's lease
  client and `removal_lease`, the pod-start reservation and `_MAKE_LIVE_LOCK`. It is a
  `kiro_crew._facade_mirror` facade over two owners: `gateway_cutover/leases.py` (the
  holder's side of a lease: its outcome, loss events, confirmations and timings) and
  `live_checkout.py` (the own-package probe the removal guard uses). Dev Fleet no
  longer installs core's pointer-provider hook
  (`gateway_cutover.cutover.install_pointer_provider`).
- `fleet_state.py` owns PR/context/resource caches, fleet projections and tombstones, and
  provision reattachment state. PR status is cached for `_PR_TTL` (300 s); the context
  `git log` is reused while the row's git facts key holds (`_CTX_LOG_CACHE`), and a log
  over `_CTX_LOG_MAX_CHARS` (64 Ki chars) is used once and never kept.
- `git_facts.py` owns the fleet view's per-worktree git facts cache (`_GIT_FACTS_CACHE`),
  the shared base snapshot (`_BASE_SNAPSHOT`, one `for-each-ref` per base move) and
  `_DIRTY_TTL`. The key is plain reads and stats of HEAD, the branch ref, the index and
  `<remote>/<base>`: bounded `O_NOFOLLOW|O_NONBLOCK` regular-file reads, inside the
  managed repo's `.git` layout only. Any refusal skips the cache and runs sandboxed git.
  Display only: a row's `dirty` may lag an unstaged edit or untracked file by up to
  300 s; removal and discard read git fresh.
- `worktree_ops.py` owns rebase and prune orchestration and the background task handles.
  Its owners hold the rest:
  - `worktree_ops_pods.py`: pod actions and the per-worktree lock `_wt_lock`;
  - `worktree_ops_removal.py`: removing one worktree, and `_GIT_MUTATION_LOCK`;
  - `worktree_ops_sync.py`: Pull + Build sync of the main checkout.
- `http_api.py` owns proxy HMAC verification, request/audit adapters, and response-shape
  translation.
- `pod_cli.py` owns every call of the `kirocrew pod` CLI and the parse of its `--json`
  answers (`listing`, `status`, `down`, `run_json`), and the relay that sends the
  backend's pod reads and pinned stops to the gateway (`install_relay`, `relayable`).
- `pods_seam.py` is Dev Fleet's side of `ctx.pods` (App Kit level 79): the checkout
  a pod must be pinned to, and the text and status each refusal code answers.
- `thread_pool.py` owns each process's own pool for the app's blocking calls
  (`blocking_executor`, built by the backend SDK's `blocking_pool`), started and
  stopped with the app in both processes.
- `_host.py` is the one module that reaches Kiro Crew's public surfaces, the backend
  SDK and the App Kit context the gateway hands each hook call; `_vendored.py` binds
  the values the app's repository copies from Kiro Crew to their owners here.
- `gateway_hooks.py` is the manifest's `backend.hooks` (see *Routes*).

Dependencies run in that direction from HTTP adapters toward the lower-level owners;
lower-level components do not call back through `server.py`. Cross-component calls use
the owning module, so mutable locks, registries, caches, and scalar state each have one
authoritative instance. The facade forwards legacy private attribute reads, writes, and
deletes to that owner, but tests patch the actual owner rather than treating the facade as
a dependency-injection namespace.

`live.py` and `worktree_ops.py` are in turn `kiro_crew._facade_mirror` facades over their
owners (the core lease module and `live_checkout`, and the `worktree_ops_*` siblings): a name is still reached as `live.<name>` or
`worktree_ops.<name>`, a patch through the facade reaches every owner holding the name,
and each facade keeps the code that rebinds the state it shares. Owners never import
their facade; new work goes to the owner of its responsibility.

The split does not change lifecycle ordering. Shutdown first closes admission and
snapshots active runs under the runtime admission lock, then kills process trees before
cancelling their workers, and only then cancels the idle refresher/reaper/prune tasks.
Destructive worktree operations retain the lock order `_wt_lock(name)` ->
`_MAKE_LIVE_LOCK` -> `_GIT_MUTATION_LOCK`; changing either ordering can strand a build or
deadlock removal against a live cutover.

## Frontend component boundaries

`website/src/apps/dev-fleet/DevFleetPage.tsx` is the page and its only import path; the
app's whole UI (the page, the owners below, `devFleetApi.ts` and their tests) lives in
that directory beside the other built-in apps' UIs, and the core SPA reaches it only
through the `/dev-fleet` row of `apps/builtinRegistry.ts`. It keeps
the page's state, effects and actions (the sync and provision poll loops, the row
actions, prune, restart and Make Live), the notification bus the page writes to,
the log-window merge and the relative-time label. The owners beside it take new
work for their part:

- `devFleetPageModel.ts` owns the fleet payload types, the sync step-marker
  protocol, the restart identity handshake and its route-independent watcher, the
  provision progress model, the prune labels and the Switch back dismissal receipt.
- `DevFleetPageMenus.tsx` owns the row-actions menu and the confirm popover.
- `DevFleetPageRow.tsx` owns a row's action buttons, its Pull+Build and provision
  steppers, the pod readout and the expanded detail panel.
- `DevFleetPagePrune.tsx` owns the prune review and progress dialogs.
- `DevFleetPageNotices.tsx` owns the notices between the header and the table.

Every other module imports the page, never an owner.

## Host grants

The core names no Dev Fleet symbol. What the app asks of the host is data in
`apps/builtins/dev_fleet/host_grants.py`, read through the core's
`kiro_crew.apps.builtin_host_grants` seam (only packages in `BUILTIN_NAMES` are read,
a row may grant only its own app, and every path it claims must sit under that app's
own `/api/apps/<app>/` or `/apps/<app>/` namespace):

| Grant | Value | Applied by |
|---|---|---|
| `build_rlimit` | yes | `apps/backend.py` spawns the backend with `RLIMIT_PROFILE_BUILD` |
| `backend_env_names` | `KIROCREW_DEVFLEET_REPO` | forwarded to every app backend by `apps/backend.py` |
| `backend_env_prefixes` | `KIROCREW_DEVFLEET_BIN_` | as above, by prefix |
| `config_top_keys` | `dev_fleet` | `config/validation.py`'s unrecognized-key warning skips it |
| `strict_internal_paths` | the five `/api/apps/dev-fleet/pod/*` verbs | folded into `dashboard.server_internal_paths._STRICT_INTERNAL_API_PATHS` |
| `relay_credential_paths` | `/api/apps/dev-fleet/pod-token`, `/apps/dev-fleet/api/pod/token` | refused to every relayed caller by `dashboard/kiro_relay/limits.py` |
| `owner_held_api_entries` | `=/api/apps/dev-fleet/pod-relay` | approved by the owner on the app's page, never by shipping the copy (`apps/manager_builtins.builtin_approved_grants`); until then the app token's call answers `403 app_permission_not_approved` (`dashboard/token_auth_app_scope.app_token_path_allowed`) |

`host_grants.py` is a data module, and the package `__init__` imports nothing: the
seam is read in the MCP servers and the config loader, which must not pay for the
gateway route graph. The route modules load only through the manifest's
`backend.hooks` (`gateway_hooks.py`, see *Routes*).

**Adopted onto its own repository.** The wheel pins the app (`apps/adoption-pins.json`,
[app-kit-platform.md § 33](app-kit-platform.md#33-former-built-in-adoption)) at
`KiroCrewCaptain/kirocrew-app-dev-fleet` with `minAppSdkLevel` 79, the level of `ctx.pods`,
through which its `pod_api` reads and its Open button's sign-in go (the `service` field of
`GET /api/gateway/live-target` needs level 78, the backend SDK's `run_git_isolated` level
77, its `copy_file_nofollow` for the `feature-demo-recording` skill's media level 62, the
exact `=/api/apps` entry its backend-down banner reads level 7, and its `agentTools`
level 2), so a
host whose record is builtin-owned swaps it in place onto that tree at a restart, keeping
`data/`, `.app_secret`, the approved grants and `enabled`; the rail keeps `/dev-fleet`
and the `Server` glyph. The repository's `app.json` declares the same `permissions` as
the wheel copy (its own namespaces, its in-gateway `pod-token`,
`create-release-worktree`, `pod-up`, `pod-restart` and `pod-down` routes and the exact
`=/api/apps/dev-fleet/pod-relay`, the exact entries of the core routes below, the pod
host sign-in grant `/api/pods/host-sign-in/*`, `=/api/apps`, `network`, `terminal` and
`pods`) and the same `agentTools`, so E9 refuses nothing. A built-in's copy approves no
`pods` (`builtin_adoption_checks.OWNER_HELD_FAMILIES`) and no `pod-relay` entry (its
`owner_held_api_entries`), so the swap carries both held until the owner approves them
once on the app's page. A data home a build before that hold registered stored both with
the rest of the copy; they read as waiting there too until that approval, which alone
records them (`apps/builtin_owner_held`, app-kit-platform). Neither declares the retired
`make-live` and `restart-gateway` entries, which no route serves. Its backend starts
from a launcher file in the adopted tree. The grants in the table above are keyed by the
installed name and read from the shipped package, so the adopted record keeps them while
the wheel copy ships. A fix to the app lands in that repository first; a change to the
wheel copy needs its `App repo:` line.

## Main Checkout Discovery

Every git operation is rooted at `MAIN_REPO`, the primary checkout whose worktrees the
fleet manages. It is resolved in this order, first hit wins:

| Tier | Source | Marker-tested? |
|------|--------|----------------|
| 1 | `KIROCREW_DEVFLEET_REPO` env var | no — taken verbatim |
| 2 | `dev_fleet.repo_path` in `config.json` / `config.local.json` | no — taken verbatim |
| 3 | `KIROCREW_PROJECT_DIR` | yes |
| 4 | the checkout this gateway is executing from (`src/kiro_crew` layout walk) | yes |
| 5 | conventional clone locations under `$HOME`: a directory named `kirocrew` or `kiro-crew` (`_CHECKOUT_DIR_NAMES`) directly under `$HOME` or under one of `repos`, `src`, `projects`, `dev`, `git`, `code`, `workplace` (`_CHECKOUT_PARENT_DIRS`), every name matched case-insensitively | yes |

Tier 5 matches directory names case-insensitively against each parent's own listing rather than joining the guessed spellings, so the resolved path is spelled the way the filesystem spells it. A blind join succeeds against a differently-cased directory on a case-insensitive filesystem (macOS) and yields a path that does not match the ones git reports for the same tree.

The marker test (`_is_kirocrew_checkout`) requires `.git`, `src/kiro_crew/` and
`pyproject.toml` together. `.git` alone is insufficient on purpose: an unrelated
repository adopted as the main checkout would have its worktrees listed and Pull+Build,
rebase and worktree-removal git commands run inside it. Tiers 1–2 skip the test *during
discovery* because the user named that path — a typo must surface as an error against it
rather than be silently replaced by a discovered checkout — but the path is still validated
once, on the attempt that resolves it, and `_repo()` — the single accessor every git argv and path build goes
through — then raises `RepoUnreadable` naming it. The gate lives in the accessor rather than
in worktree discovery because sync and the background refresher reach git without passing
through discovery, and `pull --ff-only` plus `pip install -e` inside an unrelated repository
is the worst available outcome. "Not replaced by a discovered checkout" and "not validated" are separable, and
only the first is wanted: a readable-but-wrong configured path would otherwise be operated
on rather than reported.

Module import evaluates tiers 1, 3 and 4 — two env reads and a handful of stats — because
the module is imported from the async route-registration path. Tier 2 (a config-file read)
and tier 5 (2 names under 8 parents, each read from a directory listing) run only on the subprocess executor
in `dev_fleet_startup()`. The startup result is then normalized through
`_resolve_primary_checkout`, so a hint naming a linked worktree still manages the whole
fleet.

The agent pod routes run in the gateway process and do not run the managed backend's
startup hook. Their shared operation wrapper calls `ensure_main_repo_discovered()` before
it invokes a worktree operation. This lazy gateway entry point runs tiers 2 and 5 before
`_repo()` can reject an empty import-time hint. It also preserves the unresolved retry
and resolved single-flight behavior described below.

The `/fleet` payload reports both the resolved `main_repo` and
`main_repo_inferred`. The latter is true for tiers 3–5 and false for the two
operator-configured tiers. The page surfaces an inferred path once above the fleet,
so the checkout targeted by Pull+Build, rebase, and prune is visible without adding
noise for operators who configured it explicitly.

When no tier resolves, `MAIN_REPO` is `""` — never a synthesized path. Discovery raises
`RepoNotConfigured` and `/fleet` answers `{"worktrees": [], "needs_setup": true}` with no
`error` field, which the page renders as a setup prompt. A synthesized default instead
produces a red "Discovery Error" naming a directory the user never chose, which reads as a
broken app rather than an unanswered question.

That unresolved state is retried, not latched. `ensure_main_repo_discovered()` records
"done" only once a checkout RESOLVED, and `/fleet` calls
`worktree_ops._ensure_repo_resolved()` per poll, so an operator who writes
`dev_fleet.repo_path` while the gateway is running gets a fleet on the next poll rather
than after a restart. A resolved install returns at a truthiness guard before any await,
so the retry costs nothing once there is a fleet to serve. An unresolved one re-runs tiers
2 and 5 on the subprocess executor and spawns no subprocess, because `_load_fallback_repos`
and `_upstream_remote` both decline before reaching git while `_repo()` raises; the
credential-helper warm is guarded by its own `None` sentinel, so its two `git config` calls
stay once-per-process.

Only tier 2 self-heals. `_load_dev_fleet_cfg` re-reads `config.json` on every call, whereas
tier 1 is read off this process's own environment, which no outside shell can change, so
setting `KIROCREW_DEVFLEET_REPO` still requires a restart and the setup card names the two
routes separately. A resolved path that FAILS the marker test latches too, and renders the
`RepoUnreadable` banner naming the path and the remedy. That latch is reopened by
`_invalid_resolution_is_stale` once the configured string changes: because tier 2 is
re-read per call, an operator who corrects a typo would otherwise meet exactly the frozen
banner this chain removes for the not-found case. The test compares against the string the
latching attempt read rather than against `MAIN_REPO`, which is the `_resolve_primary_checkout`
form of it, so a path that needed rewriting does not read as changed on every poll; a valid
resolution still returns at its first guard with no await, and an env-set path cannot change
inside one process, so neither pays for the reopening. Reopening also requires the config
read itself to have succeeded. An unreadable or half-written `config.json` yields the same
empty string as one naming no path, so reopening on that difference would send discovery to
the INFERRED tiers and latch a checkout the operator never named while their own setting sat
in a file this process merely failed to read, and every later git call would target it.
`_load_dev_fleet_cfg_checked` reports whether every file present parsed, and only a whole
read can say the operator's answer changed; a parseable file carrying no `repo_path` is an
answer rather than a gap, so that case still reopens. The attempt then takes ONE checked
read and hands it to `_discover_main_repo` rather than letting that function read tier 2
again, because two reads of one file can disagree: the staleness test could see a whole
corrected path and reopen while a second read returned the empty string and sent
discovery to the INFERRED tiers. That latch passes the marker test, so it is VALID and
therefore final, nothing re-resolves it and only a restart clears it. A partial read
publishes no resolution and the next poll retries against a settled file, but it does NOT
leave the operator looking for a checkout that was never the problem: the attempt recovers,
from the same checked read, the name of each config file that could not be read or parsed,
and sets `_REPO_CFG_UNREADABLE_MSG` to a neutral sentence naming it (`config.local.json is
present but could not be read or parsed`). `_repo()` raises `RepoUnreadable` with that
message ahead of the missing-checkout gate, so `/fleet` shows the Discovery Error banner
pointing at a file the operator can fix rather than the setup card. A later whole read clears
the message, so a corrected file stops the banner on the next poll. Every
global the chain writes is a function of the current attempt alone, including the
invalid-path message, which an attempt that finds nothing clears rather than inherits —
`MAIN_REPO` from one attempt beside an earlier attempt's verdict would hand `_repo()` a path
whose markers were never checked. A late resolution also restarts the background refresher,
which returns rather than idles when there is no usable checkout; leaving it stopped would serve a
fleet whose rows never refresh again, so the setup card disappears and the page looks alive
while nothing fetches (`test/test_dev_fleet_repo_reresolution.py`).

Because `""` would make `git -C ""` operate on the backend's own working directory (and
`Path("")` is `Path(".")`), no consumer reads the global directly: every site that runs git
against the checkout or builds paths from it resolves it through the `_repo()` accessor,
which returns the path or raises `RepoUnreadable` (a present config file would not read or
parse, checked first so an empty `MAIN_REPO` is not mistaken for an absent checkout),
`RepoNotConfigured` (no checkout found), or `RepoUnreadable` again (a named checkout git
cannot manage). Sites that deliberately degrade
instead of failing catch it and say what the degraded answer is — upstream-remote
resolution falls back to `origin`, build-pending detection reports nothing pending,
fallback-remote loading leaves the list empty, sync refuses with its usual
`{"ok": false}` shape, and the background refresher stops until a later resolution
restarts it. Bare `MAIN_REPO` loads outside
the accessor are limited to truthiness guards. An AST ratchet scans every Dev Fleet backend
component (`test/test_dev_fleet_repo_accessor.py`) and permits the authoritative load only
inside `repository._repo()`; helpers in every sibling module must route through that
accessor.

Every OTHER route that resolves a worktree (`/worktree`, `/disk`, `/prune-candidates`,
`/prune-run`, the pod routes, `/rebase`) reaches `_discover_worktrees` too, so
both unresolved states are converted once in `hmac_proxy_middleware` into a `409`:
`RepoNotConfigured` → `{"ok": false, "code": "repo_not_configured"}`, and `RepoUnreadable`
(a checkout was named but git cannot enumerate it) → `{"ok": false, "code":
"repo_unreadable"}`. The boundary lives in the middleware rather than per handler so a newly
added route cannot forget the case and answer a click with an uncaught 500. The page
suppresses the fleet toolbar, the row-action how-to, and the stat-card counts in BOTH states
— the fleet is unknown either way, so a count would assert a number nobody measured — which
means those routes are not offered in the first place; the 409 is the backstop for a direct
API caller.

`/fleet` is the one route that distinguishes them: `needs_setup` for the unconfigured state,
an `error` string for the unreadable one, which the page renders as the Discovery Error
banner. For a named-but-unreadable checkout the banner names the path (the user chose it);
for a present-but-unparseable config file it names that file, since the operator never got as
far as a checkout.

When a checkout WAS named and git cannot read it, the error names the mechanism that
supplied the path (`_repo_source_hint`) — the remedy is to edit that one, and listing both
leaves the user guessing which they set.

## Routes

Public routes are under `/apps/dev-fleet/api/*` (gateway proxy, session auth via token
query param or cookie); the backend subprocess serves them as `/api/*` after HMAC
verification. Route names below are relative to that prefix.

### Read (GET)

| Route | Description |
|-------|-------------|
| `/apps/dev-fleet/api/health` | Liveness + gateway **start identity**: `{status, start_id}`. `start_id` is the live unit's `ExecMainStartTimestampMonotonic` (launchd: job PID; foreground last resort: run-marker pid; `null` when unavailable); the dashboard polls it to detect the NEW process after a restart (see Action narration). Served on the proxied `/api/` namespace because the gateway only forwards `/apps/dev-fleet/api/*` to the backend. The backend reads it from the `service` object of core's pointer read (`live._gateway_start_id`), the pointer broker's cached answer, never a fresh read; core reads the identity behind that route through `gateway_cutover.service._cached_gateway_start_id`, which shares one in-flight read and reuses a finished one for 2 s (`_GATEWAY_START_ID_TTL`). The bare `/health` answers `{status}` only, with no service-manager read. It is HMAC-exempt and reached only by the gateway's own internal liveness poll. |
| `/apps/dev-fleet/api/fleet` | Lightweight worktree + pod list (polled every 12s), including `main_repo` and `main_repo_inferred`. `?fresh=1` forces cache bypass. Answers `{worktrees: [], needs_setup: true}` when no main checkout was found (see Main Checkout Discovery) and `{worktrees: [], error}` when a named checkout is unreadable. |
| `/apps/dev-fleet/api/worktree?name=` | Lazy per-branch detail: PR, commits, disk usage |
| `/apps/dev-fleet/api/pod/logs?name=&n=` | Pod log tail from `kirocrew pod logs --json -n` (recent N lines, default 120, clamped to 1..1000), redacted |
| `/apps/dev-fleet/api/run?id=` | Async run status + streamed output (last 60 lines), plus `cause` on a sync failure the gateway can name |
| `/apps/dev-fleet/api/prune-candidates` | List worktrees eligible for pruning |
| `/apps/dev-fleet/api/prune-status` | Live prune progress: per-item state machine (`items`) + backward-compatible top-level counters |
| `/apps/dev-fleet/api/disk` | Aggregate disk usage per worktree (async computation) |

### Write (POST)

| Route | Body | Description |
|-------|------|-------------|
| `/apps/dev-fleet/api/sync` | — | Pull main + rebuild (single-flight; a concurrent call is refused **409**) |
| `/apps/dev-fleet/api/worktree/remove` | `{name, force?, discard_untracked_paths?}` | Remove a worktree (stops its pod and reclaims that pod's isolated HOME first); `discard_untracked_paths` is a list of non-empty paths, else `400 invalid_discard_paths` |
| `/apps/dev-fleet/api/prune-run` | `{names[], force_names?, discard_untracked_paths?}` | Batch-remove eligible worktrees. `force_names` is a list of names to force-remove (`400 invalid_force_names` otherwise); `discard_untracked_paths` maps a worktree name to its list of paths (`400 invalid_discard_paths` otherwise). The main checkout and the live or staged worktree are never forced |
| `/apps/dev-fleet/api/pod/up` | `{name}` | Start isolated pod instance through `kirocrew pod up --checkout <path> --no-token` (re-verifies the unit is active). Every start mints nothing; the Open button gets the token from the gateway's `pod-token` route |
| `/apps/dev-fleet/api/pod/down` | `{name}` | Stop pod instance through `kirocrew pod down --json --expect-checkout <path>` (re-verifies the unit is gone before reporting success) |
| `/apps/dev-fleet/api/pod/restart` | `{name}` | Restart the pod in place through `kirocrew pod restart`, keeping its isolated HOME. On Windows, where `pod restart` refuses, it stops then starts the pod and the HOME is reclaimed |
| `/apps/dev-fleet/api/pod/provision` | `{name}` | Start async venv+dist build (returns `{run_id}`) |
| `/apps/dev-fleet/api/pod/provision/dismiss` | `{name, run_id}` | Forget a terminal provision failure when the run id still matches |
| `/apps/dev-fleet/api/rebase` | `{name}` | Rebase worktree onto `{remote}/{base branch}` |

The page's pod buttons do not call the backend's `pod/up`, `pod/down` and `pod/restart`:
a pod is a user service, which a sandboxed process may not reach, so the buttons call the
gateway's `pod-up`, `pod-down` and `pod-restart` below, and the backend's own pod reads and
pinned stops go to the gateway's `pod-relay`.

Six routes are served by the **gateway process** rather than the backend, under the
in-gateway namespace `/api/apps/dev-fleet/` (`gateway_routes.py`). The manifest's
`backend.hooks.routes` (`gateway_hooks:register_routes`) runs `gateway_routes` and
`agent_pod_api`'s route tables against a recorder and hands each route, made relative,
to the gateway's route registry, which serves an app's hook routes under
`/api/apps/<app>/` while the app is on, so nothing goes through the `BUILTIN_NAMES`
route loop. `backend.hooks.on_startup` (`gateway_hooks:on_startup`) builds the gateway
process's thread pool for the app's blocking calls and makes sure the pod trust record
exists (`pod_trust.ensure_baseline`); `on_shutdown` stops the pool. Each
hook and route call binds the context the gateway built for the app (`_host.bind`)
before any app code runs. Each handler checks the app's enabled state itself. The first
five are **dashboard-owner only** (`_require_owner_human`, which asks the context's
`require_owner`) and refuse every app token, Dev Fleet's own included:

| Route | Body | Purpose |
|---|---|---|
| `POST /api/apps/dev-fleet/pod-token` | `{name}` | Mint the pod's 2h dashboard token for the row's Open button; answers `{ok, token, url}`. Here because the pod's `/api/token/local` certifies only a caller in the gateway's own namespaces (see *Token mint runs in the gateway*), so a mint from the sandboxed backend is always refused. App tokens are refused because Dev Fleet's is readable by every build child in the backend's namespace, and a pod runs outside the sandbox |
| `POST /api/apps/dev-fleet/create-release-worktree` | — | Create `release-channel-stable` detached at the newest stable release the remote advertises (see *Create release worktree*); answers `{ok, path, name, version, ref, oid}` or a refusal `{ok: false, code, error}`. Here, not in the backend, because the checkout reads the repo's own `.git/config` and follows `include.path`, so it must run at a strict tier with credentials bind-masked — which only a gateway-driven spawn gets. Owner-only; every app token refused |
| `POST /api/apps/dev-fleet/pod-up` | `{name}` | The row's Up: the agent surface's `pod/up` verb (`agent_pod_api.pod_up_response`), so a click and a tool call start a pod the same way, under the same lock, reservation and checkout guard. Gated on the host-exec grant (`agent_pod_api._require_enabled`); denials audited as `dev_fleet_page_pod_up` |
| `POST /api/apps/dev-fleet/pod-restart` | `{name}` | The row's Restart, the `pod/restart` verb; `dev_fleet_page_pod_restart` |
| `POST /api/apps/dev-fleet/pod-down` | `{name}` | The row's Down, the `pod/down` verb; `dev_fleet_page_pod_down` |
| `POST /api/apps/dev-fleet/pod-relay` | `{args, timeout}` | One pod CLI call the sandboxed backend asks the gateway to run, answered `{rc, stdout, stderr}`. Admits Dev Fleet's own app token (`request["app"] == "dev-fleet"`), whose entry the owner approves on the app's page (`owner_held_api_entries`, see *Host grants*), and otherwise only the owner (`require_owner`, `dev_fleet_pod_relay`). Runs only what `pod_cli.relayable` admits: `ls --json` with `--orphans` / `--usage`, `status <pod> --json`, `logs <pod> --json -n <count>` with a count from 1 to 1000 (`pod_cli.MAX_LOG_LINES`), and `down <pod> --json --expect-checkout <absolute path> [--expect-missing]`, with a timeout of at most 600 s; anything else is `400 not_relayable` with a denied row. A `down` runs only when the path it names resolves to this fleet's own worktree record of that pod name (`repository._find_retained_worktree_path`: every record but the primary checkout's, a removed checkout's record included), and then against that record's path; any other stop is `403 not_this_fleets_worktree` with a denied row, and a path with a NUL byte is `400 not_relayable`. A `logs` runs only for a pod name that has a worktree record of this fleet (`_fleet_record_path`), otherwise `403 not_this_fleets_worktree` with a denied row, and the gateway redacts its answer before it leaves: the `log` field in place, output of any other shape whole, and stderr (`_redacted_logs`). A host with no usable checkout answers `409 repo_unavailable` with the sentence pod-up gives (`agent_pod_api.repo_unavailable`). Nothing it runs starts a pod or returns a credential, which is why the app token, readable by the backend's build children, may call it |

Make live, Restart, the pointer state and the removal leases are the gateway's own
routes, which name no app (app-kit-platform.md §52):

| Route | Who | Purpose |
|---|---|---|
| `POST /api/gateway/live-target/cutover` | the page, with the dashboard owner's session | Make live, its staged cancel and Switch back: `{path, dry_run?, undo?, expected_staged?}`; a real cutover returns `start_id` for the restart handshake. Owner only: a teammate, an app token (Dev Fleet's own included) and every other caller are refused `403 owner_only` |
| `POST /api/restart` | the page, with the dashboard owner's session | Restart, the one Settings → About uses: it drains running work and re-execs the gateway, which reads the pointer at its start, so with a stage pending it comes back on the staged checkout. It names no start identity, so the page reads the backend's `/api/health` `start_id` first, to wait for a different one; a restart that re-execs in place keeps it, and the dashboard then reloads the tab itself on the `restarting` step. While a worktree removal holds a lease it answers `409 removal_in_progress`, and the page shows its own sentence for that code (`restart_waits_for_removal`) |
| `GET /api/gateway/live-target` | the backend, with its app token | The pointer state `{live, staged, staged_cancel_available, previous, live_verified}` (`previous` is the pointer's validated one-level undo target, so the fleet's Undo banner needs no pointer read of its own; `live_verified` is false when `live` is the pointer's target taken on trust because a packaged gateway has no running checkout to compare it with); `pointer_broker.GatewayPointerBroker` is the client |
| `POST`, `PUT`, `DELETE /api/gateway/live-target/removal-lease` | the backend, with its app token | Take (`{path}`), renew and release (`{token}`) the lease a removal holds across `git worktree remove`, so a cutover cannot land mid-deletion; refused while a cutover is in flight. The token is the capability to renew or release |

The pointer and the lease are read and held in the gateway because the pointer file is
bind-masked from the sandboxed backend **and every child it spawns** — a nested sandbox
is denied by design, so a worktree's `npm ci` lifecycle script runs in the backend's
namespace. See *Make Live → Pointer file*. `pod-token`, `create-release-worktree`,
the three pod buttons and the relay need the gateway's host namespaces instead.

The page's five owner-only POSTs in the app's namespace, its Make live and Restart, its
read of the app list (`GET /api/apps`, for the backend-down banner) and the backend's
relay, pointer and lease calls are declared in the manifest's `permissions.api`: the five
as bare entries, and `=/api/apps/dev-fleet/pod-relay`, `=/api/gateway/live-target/cutover`,
`=/api/restart`, `=/api/apps`, `=/api/gateway/live-target` and
`=/api/gateway/live-target/removal-lease` as exact entries. The relay, pointer and lease
routes answer the backend's token only through their exact entry; the five owner-only
routes, the cutover and the restart refuse every app token in their handlers, so those
entries admit only the page's own calls with the owner's session. The compiled page reaches
them as dashboard code either way; the declaration is what lets the app repository's
bundle reach them through the scoped client once its record adopts, with nothing held
back (app-kit-platform.md § Scoped frontend HTTP transport).

### Create release worktree

`POST /api/apps/dev-fleet/create-release-worktree` materializes
`release-channel-stable` as a sibling worktree detached at the newest published
`vX.Y.Z` release, so an operator can pod it or Make Live onto it without leaving
the dashboard, finding the current tag by hand, and remembering to refresh it. The
action lives in `release_worktree.py` and runs entirely in the gateway process.

**Why the gateway, not the backend.** `git worktree add <tag>` reads the
repository's own `.git/config` and follows `include.path` during checkout, so a
hostile config could name a `filter.<name>.smudge` driver or point `include.path`
at a credential file. The checkout therefore has to run at the **strict** tier,
with `~/.aws`, `~/.ssh` and the rest bind-masked from the git child. The sandboxed
backend cannot provide that: a `mode="strict"` spawn from inside it is a
nested-sandbox passthrough that re-applies only the env scrub, not the file hides.
The gateway is unsandboxed, so it can give the child a FRESH strict sandbox — the
same reason Make Live runs here. The route is owner-only and refuses every app
token, Dev Fleet's own included, because that token is readable by every build
child in the backend's namespace.

**The trust boundary, in one statement.** No git child this action runs is ever
*less* confined than an agent's own commands. The local steps (the worktree-list,
`checkout_filter_reason` and promisor probes, `rev-parse`, `git worktree add
--detach`, the HEAD readback and cleanup) run at the **strict** tier through the
backend SDK's `run_git_isolated` (App Kit level 77), the dashboard follow-up card's
own git runner, reused not re-implemented (`-c core.hooksPath=/dev/null -c
core.fsmonitor=false`, config hooks disabled by name, `~/.aws`/`~/.ssh`/vault
bind-masked). Where it refuses for want of the strict sandbox or of a trusted git, the
same step runs at the same strict tier through `runtime._run_cmd` (`_local_git`), with
git from the app's own lookup, never `PATH`; it is unconfined only where the operator
allows unsandboxed execution and no governed floor requires a sandbox. The two network
steps (`ls-remote` and the one-tag `fetch`) run at the **stricter of `standard` and
this install's effective `agent.sandbox` tier** (`_network_tier`, the backend SDK's
`stricter_sandbox_mode`, which returns the canonical tier name, so the shipped default
`agent.sandbox = auto` reads as `standard`): on that default it is `standard`, and on
a `cc`/`strict` install they clamp UP to that tier rather than running at a hardcoded
`standard` above it. The steps ask the gateway for that tier
(`at_install_tier=True`, the backend SDK's `INSTALL_SANDBOX_MODE`), which resolves
the install's `agent.sandbox` under any governed `sandbox.min_level` floor exactly as
it does for the agent's own spawns. Either way
`_GIT_ENV_NEUTRALIZERS` pin transports to `https`/`ssh` (so `ext::`, `git://`,
`core.gitProxy` and a local-path `uploadpack` are refused by git) and reset several
code-execution config keys the fetch would otherwise honor (`core.sshCommand`→`ssh`,
`credential.helper` empty, gpg off) -- defense in depth, not a claim to close every
such key. The network steps also take two opt-ins of `runtime._run_cmd` that no other
caller passes (`_run_network_git`): the scan that lists config-defined hook names, so
each is disabled by name, runs inside the sandbox at the same tier as the step rather
than as a gateway git; and the step's own git output is read incrementally under a 4 MiB cap,
past which the child is killed and the step refuses with a worded reason, so a hostile
advertisement is not buffered whole in the gateway process. So a worktree-controlled `.git` — a planted `filter.<name>` driver, a redirected
`remote.<name>.url`/`url.<base>.insteadOf`, a `refs/replace` graft, a swapped ref —
gains the agent that wrote it nothing it could not already do at its own tier: any
credential a redirected remote could reach at `standard` is one the agent's own
`standard` commands already reach, and at `cc`/`strict` the network steps run at the
agent's tier with git credentials withheld. The filter and promisor probes and the
neutralizers are therefore **early, friendly refusals**, not the boundary; the tier is.
The promisor probe refuses a **partial clone** (`partial_clone`) before the fetch: its
filter applies to the one-tag fetch too, so the release's files would arrive only when
`git worktree add` fetched them itself, a network step outside the two the action
bounds; the refusal names the commands that hydrate the clone. The route's
main-checkout discovery (`_ensure_repo`), which runs before the action, is outside that
statement. Nor does it cover an agent session whose isolation Kiro Crew leaves to the
Kiro CLI's own sandbox (on macOS with that sandbox switched on, or the official Kiro CLI
on Windows), which these tiers do not confine.

**The cost of the clamp.** At `cc`/`strict`, `runtime._run_cmd` withholds the
credential-helper env (it adds it only at `standard`), so a PRIVATE remote cannot
authenticate: the action refuses `unresolved`/`fetch_failed` with a worded reason that
names the tier. A public remote is unaffected, and the default `standard` install is
unchanged.

**Provenance is the whole `.git`.** The newest stable tag and its commit come from
`git ls-remote` against the configured upstream (`advertised_release_commit`), and
before checkout that commit must be present locally or the action refuses
`provenance_mismatch`. That guards against a **stale or planted local tag** — one
written into `refs/tags/` — not against a writer of `.git`: git's content-addressing
refuses a loose object whose bytes do not hash to its oid, and the local verify,
checkout and readback pass `--no-replace-objects`, so a `refs/replace` graft cannot
swap the checked-out tree; but a redirected remote is honored, so config, refs and
objects are trusted exactly as
Dev Fleet's sync pull, rebase and Make Live already trust them. There is no
gateway-held canonical URL for a generic fork to anchor against, and anchoring would
not change that boundary, so the action does not. A release is a whole `vX.Y.Z` whose
parts are ASCII digits with no leading zero, nine at most (`is_release_tag`, which reads
the tag whole). Prerelease spellings (`-rc.N`, `-insider.N`) and every other `v*` name the
remote lists are dropped before anything is counted, so none of them can refuse the
action or outrank the tip; `_MAX_NETWORK_OUTPUT_BYTES` bounds the listing. Ordering is by
`apps.version.parse_version`, so `v0.10.0` beats `v0.9.0`. The action adds **no background
tag mirror** and no refresher: two `ls-remote` reads run per request, the tag listing and
then the confirm of the chosen tag's advertised commit, and the fetch
is a single `git -c fetch.bundleURI= fetch --no-auto-maintenance --no-tags
--no-write-fetch-head --refmap= --no-recurse-submodules <remote> refs/tags/<tag>` that
writes no `refs/tags/` entry and no `FETCH_HEAD`: `--refmap=` ignores a
`remote.<name>.fetch` that maps tags, `--no-recurse-submodules` stops a
`submodule.recurse` config fetching inside a submodule, the emptied `fetch.bundleURI`
stops a bundle pull that would write `refs/bundles/*`, and `--no-auto-maintenance`
starts no `git maintenance run --auto`, which would detach and keep working on the
shared `.git` after the request has answered.
No private git common dir is written either.

**A missing sandbox reads the same on every step.** A host with no OS sandbox backend
answers `sandbox_unavailable`, the route's 503, whichever step meets it: either
`ls-remote`, the fetch, or a strict local step, the probes included. The exception is a
host that permits unsandboxed execution: `agent.sandbox_allow_unsandboxed_exec` in
effect (its default on Windows only) and no governance `sandbox.min_level` floor above
`off`. There `wrap_argv` runs every step's git with no OS sandbox around it and only a
credential-scrubbed environment, the same as any agent spawn on that host that Kiro Crew
does not hand to the Kiro CLI's own sandbox. Every other refusal is a 409, a state the
operator can change.

**The destination is derived, never supplied.** It is always the
`release-channel-stable` sibling of the primary checkout (`worktree_path`), derived
from the checkout's own path rather than taken from a caller — so it is that sibling
by construction, and there is no caller-supplied parent to validate. Immediately
before the checkout, `create_release_worktree` claims the path atomically with
`os.mkdir` (an empty directory `git worktree add` checks out into): if anything
already holds the reserved name — a concurrent create, a manual checkout — the mkdir
fails and the action refuses `path_exists` WITHOUT touching it, so the only non-empty
tree cleanup can remove is one this action itself created. A worktree already registered under the
same basename at another path owns the fleet-row name this action would claim, so it is
refused `name_taken` before the fetch (the comparison resolves both paths, so it runs off
the event loop, like the destination check); so is a record still registered at the reserved
path itself with no directory there, and the refusal names the `git worktree prune`
(after `git worktree unlock`, when git kept the add's lock) that clears it. Every
failed `worktree add` refuses, and the unwind removes at most an empty directory or the
tree this request's own add made. An
add that exits with an error has already removed what it created, and one that refused
because another writer took the path after the claim has left that writer's tree, so a
non-zero exit releases only the claimed directory, and only while it is empty. An add
killed by a signal (an OOM kill, a CPU limit) exits non-zero as well: its partial tree
and locked record stay, and the next request refuses `path_exists`, then `name_taken`
with the commands that clear it. A timeout removes nothing: the checkout may still be
finishing at that path, so the refusal says so and names the `git worktree remove -f -f`
that clears the tree once it stops. A tree that the add did create but the readback refuses
is removed by git (a doubly forced remove of the one derived path); nothing deletes
the path by name, so if git cannot remove it, it is left, and the refusal names the
same command. The claim, checkout, readback and cleanup are one transaction
awaited through `runtime._run_uninterruptible`, as the worktree removal is, so a
gateway restart that cancels the request mid-checkout waits for the checkout step to
return, and for its readback or unwind, before the cancellation lands. The tree can then
exist with no reply sent, so the route writes the request's SEL record, with outcome
`cancelled`, before it lets the cancellation propagate. A hard kill of the gateway
mid-checkout is not covered and can leave a partial tree: the next request refuses
`path_exists`, and once that directory is deleted, `name_taken` until its record is
pruned. The created tree is detached, so the fleet renders it as an
ordinary row — no pinned-row UI, and **the prune rules are unchanged** (this action
adds no exemption). Single-flight under one loop lock: a second request while one runs
waits, then finds the tree present and refuses `path_exists`.

**In the page** the action is the **Create worktree from latest stable** item of the
toolbar's labelled **More actions** menu, a keyboard-operable `DropdownMenu`. Prune merged
stays the toolbar's one button and the menu's trigger is the row's second control
(`max-two-buttons-per-row` counts the trigger), so Refresh is a menu item, the first,
beside Create worktree from latest stable. The Refresh
item's accessible name is its visible label, "Refresh", and its hover `title` is
"Refresh fleet". The Create item's
visible label names the whole action and is its accessible name, so it carries no `title`
hint. While the request runs, the menu trigger shows a spinner and is `aria-busy`, and the
reopened item reads "Creating stable worktree…" and is disabled; the result is a toast
naming the tree and version, or the route's worded refusal in the page's action-error
banner.

### Agent surface (gateway process, `/api/apps/dev-fleet/pod/*`)

A second, deliberately small pod surface exists for AGENT sessions, served **in the
gateway process** rather than by the backend subprocess (`agent_pod_api.py`).

Why it is separate rather than a reuse of the proxied routes above: on Linux, an agent
session runs behind a sandbox with its own user namespace, so it cannot `connect(2)`
the systemd user-bus socket that pod lifecycle verbs need, and `kirocrew pod up` in
an agent shell fails with a bare `Permission denied`. The gateway is the process the
sandbox launcher descends from, so it holds the host bus. The agent reaches these routes the
way it reaches any tool — an MCP call, then loopback HTTP — with no D-Bus passthrough
into the sandbox. The proxied `/apps/dev-fleet/api/*` routes cannot serve this: they
require a dashboard cookie or token, which an agent does not hold, and admitting an
internal-secret caller there would expose the app's whole backend surface.

| Method | Route | Input | Description |
|--------|-------|-------|-------------|
| POST | `/api/apps/dev-fleet/pod/up` | `{worktree, memory?, cpu?, env?}` | Boot a pod, passing `memory` / `cpu` to the CLI as `--memory` / `--cpu` and each `env` `KEY=VALUE` (only `pod.env_overrides.ALLOWED_KEYS`: `KIROCREW_KIRO_BIN`, `KIROCREW_FAKE_ACP_SCRIPT` and `KIROCREW_DEV_FAKE_USAGE_FILE`) as `--env`; answers the CLI's `--json` handle (`base_url`, `port`, and `checkout`, the pod's own clone path, which the pod-e2e harness compares with its own checkout). The handle carries no token: every `pod up` Dev Fleet runs passes `--checkout <path> --no-token` (see *No pod start mints a token*). Provisioning is NOT reachable here: a cold venv + SPA build is minutes of work, and one blocking request for that dies to any timeout with no way to learn the outcome. An unbuilt worktree is refused with the CLI's own remedy; the dashboard's Provision button streams the same work under a run id |
| POST | `/api/apps/dev-fleet/pod/restart` | `{worktree, memory?, cpu?}` | Restart the pod in place through `kirocrew pod restart`, keeping its isolated HOME, and answer the same handle as `pod/up`. `memory` / `cpu` record new ceilings first |
| POST | `/api/apps/dev-fleet/pod/down` | `{worktree}` | Stop the pod and reclaim its isolated HOME |
| GET | `/api/apps/dev-fleet/pod/status?worktree=` | — | `{name, status, port, health, memory, cpu, unit, home, pin, checkout, build, backend_present}`, as `pod status --json` reports it |
| GET | `/api/apps/dev-fleet/pod/list` | — | `{pods: [{name, port, health, memory, cpu, unit, home, provisioned}]}` for every pod active on the host, unfiltered by repo, the rows as `pod ls --json` prints them |

Contract:

- **Gated on the app's host-exec grant** (`_require_enabled` reads `host_exec_granted`, which the gateway writes on an owner enable, not the agent-writable `installed.json`). The route
  registry serves these routes while that agent-writable record says Dev Fleet is on,
  so the record alone must not be what lets a pod start.
- **An install enabled before the grant existed is asked once** (`grant_card.py`). When
  an agent's pod tool call (`agent_tools.handle_agent_tool`) finds no grant while
  `installed.json` says Dev Fleet is on, it asks the gateway for the grant through
  the App Kit context, `ctx.lifecycle.request_host_exec_grant` (level 74), for this
  app's own name only. The gateway raises one person-only approval card in the
  calling chat, only while the record says Dev Fleet is on and governance permits
  activating it. The card states only what the gateway measured: an agent asks to
  start pods, which run code outside the sandbox, and Dev Fleet shows as on but holds
  no grant. It never claims the owner turned the app on, since the record is
  agent-writable. The app writes only the card's question, the first half of its
  detail line and the refusal an agent reads while the card is open; the gateway
  writes the rest. The grant is written only when the card's shared-decision record
  names the owner as the responder, after the gateway reads the record and governance
  again under the record lock `disable_app` holds, so a disable in between writes
  nothing. Every decision is a Security Event Log row (`dev-fleet.host_exec_grant`).
  A Trust or YOLO sweep leaves the card open; an app token cannot resolve it; an answer
  with no verified person (the bare resolver, a channel button, an expiry) or a
  teammate's answer writes nothing. The record is only the reason to ask: a forged one
  raises the card at most. One card is open at a time; the call waits up to
  `ANSWER_WAIT_SECS` (20s) and is otherwise refused with "the owner was asked, call
  again". The owner's own no is kept until the gateway restarts, so no second card follows
  it. The owner's own pod buttons and the other routes never raise the card.
- **A start boots only a checkout the owner registered** (`pod_trust.start_refusal`,
  called from `worktree_ops_pods._pod_up_locked`, which every Dev Fleet start
  reaches: these routes, the dashboard's Up and Restart, and Windows' down-then-up
  restart). The main checkout is registered when the owner set it
  (`KIROCREW_DEVFLEET_REPO`, `dev_fleet.repo_path`), when it is the checkout the
  gateway runs from, or when the gateway recorded it in the app's sealed record
  (App Kit level 54), `dev-fleet.record.json` in the crew home's `host-exec-grants`
  directory, which every sandbox mounts read-only and only the gateway writes. The
  gateway reads and writes it through `ctx.sealed_record`; the backend reads it with
  the backend SDK's `read_sealed_record`. A record that exists and cannot be read as
  one reads as `{}`: it registers no checkout and is not "no record". The file the
  record was before, `dev-fleet.pod-trust.json` in the same directory, is copied into
  the sealed record once (`_settle`) and never written or deleted. The start passes
  the checked checkout to `pod up --checkout`, which pins it under the pod's name
  lock and refuses a pod already pinned elsewhere, so the CLI cannot resolve the name
  to another worktree. `mark_fresh_baseline` writes an empty record when there is no
  record, and reads no grant: a missing record is a first run, however Dev Fleet was
  turned on (the dashboard, `kirocrew app enable` while the gateway is stopped, or the
  grant prompt). It runs from `gateway_routes.register_routes`, which the routes hook
  calls only while Dev Fleet is on, and again from `ensure_baseline` (the hooks'
  `on_startup` and `_run_op`), so a first write that did not land is written before a
  pod can start. A host whose Dev Fleet last ran before pod trust and has no record
  gets the empty record too; if its checkout was found by discovery, the first pod
  start asks for `dev_fleet.repo_path`, which takes effect with no restart. The
  worktree's own files, source and
  `.venv` alike, are agent-writable by design, so nothing here vouches for them: a
  check of the venv's launcher would stop nobody while the editable install imports
  agent-written source. Residual: the check is at start, while a pod's later
  `Restart=` re-exec reads its pin again from the agent-writable pods directory.
  `kirocrew pod up` typed in a terminal is the owner's own command and is not gated;
  a sandboxed shell reaching it over the user bus is the residual under "Scoped
  user-bus locator forward".
- **No operator opt-in and no per-call approval, deliberately.** A pod runs the code
  in a git worktree an agent can write, started by the per-user service manager
  (systemd `--user` on Linux, launchd on macOS or Task Scheduler on Windows), so it
  executes outside the agent's sandbox. That reachability is Kiro Crew's DOCUMENTED
  posture rather than something these routes introduce: `security.md`, under "Scoped
  user-bus locator forward", records that sandboxed agent shells legitimately run
  `systemctl --user` and the `kirocrew pod` CLI, and names the residual in the same
  paragraph; the builtin `pod-e2e` skill has always told agents to boot pods. An
  extra gate here would not close that residual — every other path to it stays open —
  it would only stop the agent-driven QA loop these routes exist to restore. Agent
  pod control is an intended capability, so it is not gated. State the residual
  precisely rather than comfortably: on a host whose OUTER sandbox denies the user
  bus, these routes are the one path from an agent-writable worktree to code running
  unsandboxed as the user, so enabling Dev Fleet on such a host now carries that
  surface. App admission policy can deny the app outright where that is unwanted.
- **Named one by one in `dashboard.server_internal_paths._STRICT_INTERNAL_API_PATHS`** (declared as the app's
  `strict_internal_paths` host grant, see *Host grants*), never as a
  `/api/apps/dev-fleet/pod` prefix. That table is exact-or-prefix
  (`path == entry or path.startswith(entry + "/")`), and this app's neighbourhood
  includes worktree prune and the Make Live cutover, which must not become reachable
  by holding the internal secret.
- **STRICT, not mixed** — no browser calls them. Each handler re-asserts local origin
  AND `internal_auth`, because a `local_only=False` deployment reclassifies strict
  paths as mixed (same reason `/api/computer-use/frame` re-asserts both). Local origin
  is the UNION of the AF_UNIX socket and a loopback address, mirroring the
  middleware's own `_unix_sock is not None or is_loopback(...)`: `mcp_core` prefers
  the gateway's unix socket whenever the file exists, and `request.remote` is empty
  over AF_UNIX, so testing the loopback half alone would refuse every call on the
  platform pods actually run on.
- **No pod logic of its own.** Every handler delegates to the same `worktree_ops`
  helpers the dashboard's buttons call, so "up" means one thing and a pod's status
  has one definition.
- **No pod start mints a token.** Every `pod up` a Dev Fleet start runs (these
  routes, the agent tools, and the dashboard's Up) passes `--checkout <path>
  --no-token`; `pod restart` never mints. A `token` key the CLI still prints is
  dropped from the handle, so no start answers a credential. The CLI's `--no-token`
  writes the `pod.token` audit outcome `skipped` with `reason=no-token`. The one mint
  is the Open button's: the
  gateway's owner-only `POST /api/apps/dev-fleet/pod-token` mints a 2h sign-in token
  through the App Kit context's `ctx.pods.mint_token` (level 79), for the machine
  owner's own dashboard request alone, so an app token and a Shared Crew member are
  each refused. The seam compares the pod's pin with the worktree's checkout under
  the pod's lock, in the hold the mint runs in, and writes the call's one Security
  Event Log row (caller `app:dev-fleet`), never the token. The mint runs in the
  gateway on Linux because of who the pod's `/api/token/local` will certify: that
  route gates on `local_owner_bootstrap_allowed`, which on Linux requires the CALLER
  to share the pod gateway's user and mount namespaces (or, on a kernel without user
  namespaces, its mount namespace). The sandboxed Dev Fleet backend runs in its own
  user namespace, so the pod would refuse a mint from there; the gateway is the
  host-namespace process the sandbox launcher descends from, so it is the one the pod
  accepts. This does NOT widen `/api/token/local`: a sandboxed foreign process is
  still refused.
- **Refusals are 409 with a literal `code`** (`pod_up_failed`, `pod_restart_failed`,
  `pod_restart_unsupported` on Windows, `pod_down_failed`, `pod_status_failed`,
  `pod_list_failed`, `repo_unavailable`); malformed input is 400
  (`invalid_worktree`, `invalid_body`, `invalid_limit`, `invalid_env`). A refused lifecycle op is a host-state
  answer, not a gateway bug. `repository._repo()` raises when no main checkout is
  configured, and every verb's shared wrapper (`_run_op`) answers that as
  `repo_unavailable` rather than letting a setup problem surface as a 500.
- **Every lifecycle CHANGE and every guard denial is written to the Security Event
  Log**: the caller is unattended, so the trail is what makes the run reviewable. A
  change is a row through the App Kit context's audit writer (`_host.audit`), caller
  `app:dev-fleet`, operation `dev-fleet.dev_fleet.agent.<op>` (`pod_up`,
  `pod_restart`, `pod_down`, `pod_provision`). A caller the guard refuses is the
  context's own denial row (`dev-fleet.local_internal_caller`). The read verbs are not
  audited there, because they change nothing and the framework-level tool log already
  records the call; `pod_api` is the exception, and the `ctx.pods` seam writes its row.

The model-facing half is the `pod_up` / `pod_restart` / `pod_down` / `pod_status` /
`pod_ls` tools, which this app declares in its own `app.json` (`agentTools`, namespace
`pod`, so the names are the ones these tools always had) and `kirocrew-core` lists and
forwards ([app-kit-platform §30.1](app-kit-platform.md)). No code of this app runs in
that MCP server. A call reaches `POST /api/app-tools/call`, which hands it to the one
route `agent_tools.py` adds to the manifest's `backend.hooks.routes`
(`gateway_hooks.py`) in the gateway, `POST /api/apps/dev-fleet/agent-tools`; the seam
serves a tool from an app's own gateway route when it registered one, so the
sandboxed backend is never asked. That route re-asserts the caller gate above and the
host-exec grant, runs the same verb the matching `pod/*` route runs
(`agent_pod_api.pod_*_response`), reads its answer as the core's gateway client read a
route's (a refusal becomes `{error, code}` with its message scrubbed by the context's
outbound pass, `_host.scrub`) and answers with the reply the core tool rendered. Each
tool is declared `result: "text"` with its wait (210s to start or restart, 180s to
stop, 45s to read: a pod read spawns a `python -m kiro_crew pod` child in the
gateway, which 10s cannot cover) and the core tool's bounds (a worktree of at most 200
characters, `memory` / `cpu` of at most 16). The `pod/*` routes above are unchanged.
The core redacts that reply as it relays it. No answer carries a credential: a start
answers the pod's `base_url`, port and checkout, and the start tools' descriptions
name no token. `pod_up` on a running pod leaves it running.

Three more tools have no `pod/*` route; they are served only through the
`agent-tools` route, so they add nothing to `strict_internal_paths`:

- **`pod_api`** (`agent_pod_api.pod_api_response` → `worktree_ops._pod_api` →
  the App Kit context's `ctx.pods.api`, level 79) sends one GET or HEAD to a running
  pod. It needs the manifest's `permissions.pods`, which the owner approves once; an
  update that adds it holds it until they do. The gateway mints the pod's credential,
  spends it on that one request over the pod's own unix socket and scrubs it from the
  reply, so neither the agent nor the app holds it. The seam sends nothing but GET
  and HEAD, refuses with nothing sent a route that mints, returns or manages a
  credential and a read only the pod's owner may make (such as
  `GET /api/config/kirocrew`), acts only on a pod pinned to this worktree's checkout,
  compared under the pod's lock, and writes one Security Event Log row per call, a
  refusal included (`pod.api`, caller `app:dev-fleet`). A refusal answers
  `pod_api_<code>` with the status `pods_seam` gives it. The tool takes no
  `allow_write` and no request body. The reply body is cut at 50,000 characters.
- **`pod_provision_start` / `pod_provision_status`** run `worktree_ops._pod_provision`
  (the Provision button's run, sandboxed `strict`) in the gateway and answer at once
  with its run id; the status reads that run's state and last 40 output lines, and
  answers only for a run this gateway started for that worktree.

Pod configuration is the owner's own `kirocrew pod api <worktree> PATCH
/api/config/kirocrew ... --allow-write` in their terminal (a dotted `path` and
`value`), then `pod_restart`, which keeps the data directory and applies
restart-marked keys.

A pod's environment names the host's `engines/kas` as `KIROCREW_BUNDLED_KAS_DIR`
(`pod.runtime._share_host_kas_engines`), so a pod whose KAS pin the host already
installed runs that engine instead of downloading it. This saves the download and is
not a boundary: the pod gateway runs outside the agent sandbox and can write there.

## Authorization

The backend-proxied endpoints (`/apps/dev-fleet/api/...`) inherit gateway session
auth with no additional RBAC — all authenticated users can manage worktrees, and
destructive operations (remove, prune) require client-side confirmation dialogs in
the frontend. Make live is the exception: core's `POST /api/gateway/live-target/cutover`
is the machine **owner**'s alone and refuses every app token, because the pointer it
writes selects the code the gateway executes next (see *Make Live → Pointer file*).
Restart is the dashboard's `POST /api/restart`, unchanged: its owner gate admits the
owner and a Shared Crew teammate, refuses every app token in the handler, and reads no
app grant, so it works on a host with no app installed. The in-gateway `pod-token`,
`create-release-worktree` and the page's three pod buttons (`pod-up`, `pod-restart`,
`pod-down`) take the owner-only gate too. The in-gateway `pod-relay` admits Dev
Fleet's own app token once the owner has approved its entry on the app's page, and an
owner request otherwise. Core's pointer and lease
routes admit only an app token whose app holds their approved exact entry.

## Input Validation

- `name` parameter is validated against the discovered worktree set before any operation.
  The agent surface's `pod down` also accepts a missing checkout only when this
  repository retains the matching git worktree record (see *Pod identity guard*).
- Ambiguous worktree names (multiple checkouts with same basename) return HTTP 400
- `force` must be a boolean when provided
- Main worktree removal is always refused regardless of force flag

## Prune Rules

`_prunable` answers one verdict `code` per worktree. Three classes are eligible:

1. **PR merged** (`merged`) — GitHub PR state is `MERGED`, the worktree is not dirty,
   and the branch head OID is contained in the PR head. `git cherry` is not consulted:
   it never reports 0 for a squash merge.
2. **PR closed unmerged** (`closed`) — the same head-containment check against the
   closed PR's head, and not dirty. Nothing guarantees this content is on the base
   branch, so the verdict carries `unmerged_commits` when the branch has commits the
   base branch lacks, and the class is pruned through the MANUAL path only.
3. **Empty + stale** (`empty`) — zero own commits, not dirty, and older than 48 hours.

The fleet row's `shipped` flag (`fleet_state.py`) picks the page's Remove dialog: true
offers the "PR merged — safe to remove" dialog, false the unmerged-work one. It is true
only when the PR is merged into the repository's default branch (the PR lookups read
`baseRefName`, kept as the internal `_base` field), the worktree is positively clean,
it is not the main worktree, and its head is known. Like the `merged` verdict it does
not consult `git cherry`, so a clean squash-merged worktree counts as shipped.

Refusal codes: `merged_dirty`, `merged_unverified` (head or PR OID unknown),
`merged_new_commits` (commits after the PR head), `closed_dirty`, `closed_unverified`,
`closed_new_commits`, `fresh` (empty but younger than 48h), `active` (own commits),
and `dirty_check_failed`. `merged_dirty`, `closed_dirty` and `active` can be overridden
by discarding or forcing. The auto-prune reaper (`_auto_prune_once`) removes only
`code == "merged"`; `closed` and `empty` stay manual.

### Parallel execution & per-item progress

`prune-run` accepts a batch of names and processes them **concurrently** rather than one
at a time. The design separates the two cost classes:

- **Expensive per-item phases are concurrency-bounded.** The fresh `_prunable`
  re-verdict (which makes `gh`/`git` network calls) runs under an
  `asyncio.Semaphore(4)`, so a batch is bounded by the slowest ~4 items at a time
  instead of the sum of all of them. Pod shutdown remains inside the make-live
  exclusion window because removal must continuously protect the target from the
  final live/staged re-check through deletion.
- **Git mutations are serialized.** The `git worktree remove` + branch `update-ref -d` for
  every removal — including the single-worktree remove handler and the auto-prune reaper —
  run behind one shared `asyncio.Lock` (`_GIT_MUTATION_LOCK`), because they mutate the
  shared main-repo `.git` state (worktree admin dir + `packed-refs`). Concurrent git
  mutations would otherwise race on those lock files.
- **Lock order: `_wt_lock(name)` → `_MAKE_LIVE_LOCK` → `_GIT_MUTATION_LOCK`.**
  This order must never be reversed. `_MAKE_LIVE_LOCK` is an `asyncio` lock, so it
  serializes only within the backend process; the exclusion against the gateway's
  cutover is the gateway-held removal lease (`/api/gateway/live-target/removal-lease`)
  the removal takes before deleting. Every removal first acquires the worktree lock,
  then acquires the make-live lock before the live/staged protection re-check and holds
  it through deletion. A concurrent rebase cannot claim the checkout after removal's
  initial fail-fast check, and a concurrent cutover cannot stage the target between
  the protected re-check and `git worktree remove`. Forced prune delegates to the same
  internal removal path rather than pre-acquiring either lock.
- **Rebase gate.** `_worktree_remove` refuses immediately if `_wt_lock(name)` is already
  held, then acquires and holds that lock through deletion. The unlocked check and
  acquisition are adjacent with no intervening await, so acquiring a free `asyncio.Lock`
  does not yield an interleaving point. Rebase holds the same lock across fetch, rebase,
  and abort; deletion can therefore neither begin during a rebase nor race one that starts
  after the initial check.

**Failure isolation:** each item is driven to a terminal state independently — one item
failing (a `gh` timeout, a stuck pod, or an unexpected exception) never aborts the rest of
the batch, and every item is finalized exactly once (terminal status + `done` bump).

**Per-item status API:** `prune-status` returns an `items` map keyed by worktree name,
each `{status, error}` where `status` is one of `pending | verifying | stopping_pod |
removing | done | failed`. The top-level `running`, `total`, `done`, `current`, and
`results` fields are retained for API-shape compatibility (the auto-prune reaper and older
consumers). Note that under parallel execution `current` is **best-effort**: it names one
of the currently in-flight items (never a completed one; `None` when idle), not "the"
single item being processed — new consumers should read `items` instead. Duplicate names
in a `prune-run` request are deduplicated (order-preserving) before workers launch, so a
name never has two workers racing to remove the same worktree. The frontend renders
`items` as a per-item checklist (status chip + inline
failure reason); the preview dialog maps the kept-list verdict codes to human-readable
reasons so users can see why a worktree is a candidate or is kept.

**Scan feedback:** the preview that opens that dialog (`prune-candidates`) runs `git` per
worktree, but asks GitHub once per `_PR_BATCH_HEADS` heads: `fleet_state._fetch_pr_rows` fetches every
upstream PR of every head up front, in one `gh api graphql` call of aliased
`pullRequests(headRefName:)` connections, the same newest-first rows
`gh pr list --head <branch> --state all` returns. Each verdict rules on its head's rows
exactly as on its own query; a head whose batch failed, and a PR found only in a legacy
repo, are still looked up alone, and the removal re-check never reads the batch. The
fleet rebuild uses the same batch for the branches whose cached answer is missing or
stale (`_pr_statuses`, one freshness rule `_pr_cache_fresh` shared with
`_pr_status_cached`), so the background refresher asks for its stale branches in one
batch per `_PR_BATCH_HEADS` heads rather than once per branch; a single stale branch, and
a head a failed batch did not answer, keep their own `gh pr list`. The
per-worktree verdicts run concurrently, bounded by `_PRUNE_CONCURRENCY` (the same bound
the parallel prune workers use), because a serial scan of a large fleet exceeds the
gateway app proxy's 30s `_PROXY_TIMEOUT` and returns a 504. The scan is read-only git
(`rev-parse`, `status`, `rev-list`/`cherry`, `merge-base`) and never takes
`_GIT_MUTATION_LOCK`, which only the destructive removal path holds; candidate and kept
lists are emitted in discovery order regardless of which verdict finishes first. Even
concurrent, the scan takes time on a large fleet, so the Prune merged button swaps its
trash glyph for a spinner and sets `aria-busy` for the duration: disabling alone is
indistinguishable from a wedged page, and a user who reads it as hung clicks again or
reloads mid-scan.

The merged/closed head-OID check (`_fetch_pr_head_oid`) resolves the PR by
`gh pr list --head <branch> --state all`, not `gh pr view <branch>`, so a merged PR whose
head branch was deleted on merge still resolves its head OID and its worktree becomes a
candidate rather than being withheld as `merged_unverified` forever. The lookup reads the
whole PR set for the head and authorizes removal only when no `OPEN` PR is present; it
requests one row beyond a fixed ceiling and fails closed if the head carries more PRs than
that ceiling, so a reused branch name can never authorize removing new work.

## Pod Integration

Pods are Kiro Crew's, and the `kirocrew pod` CLI is their public interface. Dev Fleet
imports from `kiro_crew.pod` only `provision` (for `has_venv` / `has_dist`) and,
through `_vendored`, a few values: the pod CLI's own config, which holds each pod's
env file and so its pinned checkout, the env-override allowlist, and the pod-name
pattern. The `provision` import is optional and degrades gracefully. `runtime._POD_IMPORTED`
says the import worked; `runtime._POD_AVAILABLE` says this platform's pod service
manager is present (`systemctl` on Linux, `launchctl` on macOS, a trusted
`schtasks.exe` on Windows), and with none Dev Fleet skips pod-state checks instead of
failing closed on every removal. `runtime._load_cfg` returns where the pod CLI keeps
each pod's env file, which the pin guard reads, and `None` where pods cannot run or
that cannot be worked out, which the guard reads as "cannot verify" and refuses.

Every pod read and verb is one CLI process, through `pod_cli.py`, parsed from its
`--json` output:

- `pod_cli.listing(orphans=, usage=)`: `pod ls --json` with `--orphans` and `--usage`
  as asked, one call per fleet refresh shared by every worktree row. Each running pod
  carries its port, the CLI's identity-gated `health` (a port another process holds
  reads as foreign, `HEALTH_FOREIGN`, `-2`, which the fleet row treats as unhealthy),
  its unit, its home and its limits; `--orphans` adds the HOMEs left with no running
  pod and whether anything is seen using each (`unused`), and `--usage` the unit's
  live readout. A refused `--orphans` call is followed by a plain `pod ls --json`, and
  the orphans then read as unknown.
- `pod_cli.status(name)`: `pod status <name> --json`, which only a user action may
  call, because on Windows every such process creates and deletes one scheduled task.
  Its `backend_present` is the answer of the CLI's `require_backend` gate.
- `pod_cli.down(name, checkout)`: `pod down <name> --json --expect-checkout <path>`,
  plus `--expect-missing` for a worktree already gone. It is read whole on every exit
  (`DownReport`): `outcome` is `stopped`, `reclaimed`, `handed_over` or `failed`, with
  the guard that refused, the pin read under the lock, and whether the pod was up and
  had a HOME. Only `stopped` and `reclaimed` count as done.
- `pod logs <name> --json -n <n>` for the logs tab, redacted.
- `provision.has_venv(path)` / `provision.has_dist(path)`: "present AND built
  from the artifact's current build input" checks (offloaded): a filesystem probe
  gated by a per-checkout provenance stamp (see *Build-state provenance* below);
  the Fleet poll calls `has_venv(path, require_stamp=False)` for the primary
  checkout, whose venv Pull + Build rebuilds without stamping

A failed call raises `PodCliError`: a non-zero exit, whose `pod: <msg>` refusal is
kept, redacted; output that is not JSON; or JSON of another shape. A caller never
reads a failed call as "no pods".

Where a call runs. Kiro Crew's sandbox keeps the user service manager from sandboxed
processes, so the backend hands the calls `pod_cli.relayable` admits (`ls --json`
with `--orphans` / `--usage`, `status <pod> --json`, `logs <pod> --json -n <count>`
with a count from 1 to 1000, and `down <pod> --json --expect-checkout <abs path>
[--expect-missing]`, each with a timeout of at most 600 seconds) to the gateway's
`pod-relay` route, which runs the same CLI as the gateway's
own child (`server.main` installs `pointer_broker`'s relay through
`pod_cli.install_relay`). Every other call, and every call made in the gateway, runs as
Dev Fleet's own child through `runtime._run_cmd`, which keeps the user service manager
reachable (`keep_session_services`) only for the verbs that drive pod units. Starting
a pod is never relayed: it runs a checkout's code outside the sandbox, so the page's
buttons call the gateway's owner-only `pod-up` / `pod-restart` / `pod-down`, and the
agent tools run in the gateway.

The service-manager probe is the CLI's. On Linux, `runtime.require_backend()` in
`kiro_crew.pod` runs `systemctl --user is-system-running` once at pod verb entry, and so
in the `pod status --json` each Dev Fleet removal safety gate runs. `kirocrew doctor`
runs the same probe for its advisory row. A provably absent bus address returns
`no_session` without spawning systemctl, and that pre-spawn check is the only source of
backend absence. Every spawned probe failure is operational except a positive
permission-denied match, which is `sandboxed_away`; neither can become
`PodBackendAbsent`. The CLI resolves `systemctl` and `launchctl` through
`platform_compat.trusted_system_bin()`, never `PATH`, and with no trusted executable
the operation fails closed, so Dev Fleet refuses removal instead of treating the host
as unable to contain a live pod.

The blocking calls Dev Fleet makes itself (a filesystem probe, a pin read, a process
tree kill) run on its own thread pool, `thread_pool.blocking_executor()` (the backend
SDK's `blocking_pool`, eight workers), which each process builds when it starts the
app (`gateway_hooks.on_startup`, `server.dev_fleet_startup`) and shuts down when it
stops, so worktree removal never blocks the event loop.

Pod lifecycle verbs (`up`/`down`/`restart`/`provision`) shell the CLI via
`_find_cli()` = `[sys.executable, "-m", "kiro_crew"]`, the **package** entry
(`kiro_crew/__main__`, which also runs the required SSL-cert / UTF-8-console
setup), never `-m kiro_crew.cli`. `kiro_crew/cli.py` has no
`if __name__ == "__main__"` guard, so `python -m kiro_crew.cli <cmd>` imports the
module, runs no `main()`, and exits 0 with no output, which would turn every pod op
into a **silent no-op the backend reported as success**. As defence-in-depth, a start
and a stop both re-check `pod_cli.listing()` after the CLI returns and fail closed
(`pod not active after start` / `pod still active after shutdown`): a CLI exit 0
is never taken as proof of the state change, in either direction.

### Per-pod env file encoding

The per-pod env file is hand-editable, so its readers accept what a Windows
editor saves. `runtime.read_env_file` decodes it with the data home's `.env`
decoder (`config.loader.decode_env_bytes`): a UTF-8 byte-order mark marks the
file as UTF-8 and is dropped, so the first variable keeps its name, and a
UTF-16 or UTF-32 file raises `PodError` telling the operator to save it as
UTF-8. Returning `{}` there instead would launch the pod without the operator's
variables and let `write_env_file` overwrite the file it could not read.
`write_env_file` writes a UTF-8 mark back when the file had one, so a
non-ASCII value keeps decoding as UTF-8 after a merge rather than falling to
the locale decode. The mark is read off the bytes of the merge's one base read,
never from a second open of the name.
`read_env_file` answers `{}` for a file it cannot read, on purpose, for boot
and display. `write_env_file` does not merge onto that answer: it reads its
base strictly (`_read_env_bytes_for_write`). A missing file starts empty; the
read goes through `atomic_write.retry_read_sharing_window`, which rides out a
Windows sharing hold, and any read failure left after that raises `PodError`
before anything is written. Merging onto `{}` would
publish only the update and drop `CHECKOUT`, `PORT`, `SEED` and `APPROVAL`, and
a dropped `APPROVAL` boots the pod on auto-approve. `pod up`, `pod restart` and
the checkout pin stop with that message, and the operator runs them again.
`_parse_env_text` also drops a leading mark, for `runtime_ports._read_peer_env`,
which decodes the bytes itself, and Dev Fleet's strict pin reader does the same.

The base read never follows a link at the env file's name. The pods directory
is writable from inside the agent sandbox, and the writer runs outside it (the
pod CLI, or a gateway-side caller of `pin_checkout`), so a `<name>.env` swapped
for a link to a credential file would otherwise be parsed through the link and
published back as a regular file the agent can read. The open is
`platform_compat.open_file_no_reparse` with `links_only`: `O_NOFOLLOW` on POSIX,
the reparse point opened as itself on Windows, where a symlink or junction is
refused and a file whose reparse tag holds its own data (a cloud-files
placeholder) still opens. A refused link raises `PodError` saying the file is a
link and leaves it as it is. After that open, whether it found the file or not,
the resolved path also goes through the seed reader's `is_sensitive_path` gate,
and one that resolves into a protected location is refused the same way.
`read_env_file` keeps its by-name read: its callers read only the fixed keys a
pod defines (`CHECKOUT`, `PORT`, `PORT_AUTO`, `SEED`, `APPROVAL`, `CRONS`,
`EMBEDDINGS`, `MEMORY`, `CPU` and the `--env` allowlist) as boot settings, and
the one value written back from them is a port number the allocator validated.

### Pod runtime ownership

The pod CLI and the pod test suite reach the pod runtime as one namespace,
`kiro_crew.pod.runtime`. Dev Fleet reaches pods through the CLI and the App Kit
context's `ctx.pods`, and binds only the runtime's name pattern (`_NAME_RE`, through
`_vendored`). That module holds the core: pod names and the
pod exception types, the per-pod env file, git worktree resolution, a pod's
identity paths, the `systemd --user` adapter with the launchd / Task Scheduler
dispatch (`require_backend`, `is_active`, `main_pid`, `unit_state`,
`active_names`, `recent_journal`), the lifecycle locks (`pod_name_mutex`,
`pod_plane_mutex`), seed sanitization, `build_pod_env` and `_ensure_pod_dir`. Six
owners build on that core. The core imports them at the end of its own body, once
its own names are bound and before it installs its forwarding, so each owner's
module-level bindings are taken when `kiro_crew.pod.runtime` is imported, as they
were when it was one module, and never later inside a test's patch of the module
they come from:

| Owner | Owns |
|---|---|
| `runtime_ports` | `derive_port`, the recorded-claim scan and `allocate_port` |
| `runtime_attestation` | `port_owner`: the gateway PID record against the service manager's `MainPID`, with listener corroboration (`OWNER_FOREIGN` only when listeners exist and none is the pod's) |
| `runtime_client` | `health`, `published_credential`, `mint_token` and `pod_api`, each gated on that verdict. `mint_token` and `pod_api` take an optional `deadline=`, a `time.monotonic()` instant every exchange of the call ends by, `pod_api`'s own mint included: it rides `loopback_http`'s deadline socket, whose every connect, send and receive waits at most the time left, so a pod that sends a byte inside each per-wait timeout still ends the call by then, which raises `PodError`. An error answer is closed with the call, its socket with it, so no exchange outlives the call. Only `ctx.pods` passes one ([app-kit-platform](app-kit-platform.md) section 40); the CLI passes none, and each wait keeps only its own timeout. Dev Fleet reaches `mint_token` and `pod_api` only through `ctx.pods` |
| `runtime_home` | fixture seeding, the OS home and runtime auth store, `cleanup_home`, `orphan_homes` |
| `runtime_lifecycle` | `start_pod`, `stop_pod` (drain, reclaim, verify), `halt_pod` (stop only, HOME kept) and `install_backend` |
| `runtime_boot` | `boot`, `pod exec` and the terminal-refusal record |

`runtime.<name>` keeps resolving for every name the owners took over (the table
`runtime._EXPORTS_BY_OWNER`): a read is answered by the owner, and a write or
delete — a test's monkeypatch — is forwarded to it. The owner is looked up by its
dotted name through `importlib.import_module` on each access, which answers from
`sys.modules` and waits on the import lock for an owner another thread is still
importing. So `monkeypatch` and `mock.patch` round-trip, nested or mixed.
`__all__` lists every public name, so a star import carries the moved names too.

`mock.patch(..., create=True)` on a forwarded name would delete the owner's binding
when it exits, so `test/test_pod_runtime_refactor_create_guard.py` fails on such a
patch. It reads every test file that mentions `patch` and `pod` or `dev_fleet`, the
packages that bind the runtime, and resolves the patch callable and target from the
file's syntax: import aliases, name assignments, `importlib.import_module` and
`pytest.importorskip` of a known string, module-name strings, f-strings,
concatenation, and the `rt` the pod CLI and Dev Fleet bind. A name is looked up
first among the enclosing functions' parameters. A target that is a parameter, a
call's result, a name bound only from another call or subscript, or text it cannot
spell fails as `<dynamic>`; a def, a class or a literal is read as not the runtime.

Owners read core names as `runtime.<name>` at call time, and another owner's names
through that owner's module, so a patch of any of those names through `runtime`
reaches every reader. A module the runtime imports (`time`, `launchd`, `pinned_fs`)
is one shared object: patch its attributes, such as `runtime.time.sleep`. The names
bound to a module once the owners have loaded (`runtime._MODULE_NAMES`) are refused
through `runtime`, both a write of anything else and a delete, because each
importing module holds its own binding; every other name takes any value and gives
it back. This is the opposite choice from the Dev Fleet backend facade above, where
tests patch the owner: here the facade is the permanent surface every caller
already uses, not a migration step. The core stays in `runtime.py` because
repository gates and other specs cite it there: the spawn-audit allowlist, the
subprocess-encoding baseline, `require_systemd`, seed sanitization and
`build_pod_env`. Purging `kiro_crew.pod.runtime` from `sys.modules` and importing it
again is unsupported, because every owner holds the core module object.

### Pod identity guard

Pod names are global basenames while Dev Fleet scopes worktrees to `MAIN_REPO`,
so every pod verb first runs `_pod_checkout_guard`. It resolves the name to this
repo's worktree, reads the pod's pinned `CHECKOUT` strictly, and refuses when the
pin names a different checkout, carries no verifiable `CHECKOUT`, or is absent
while a unit under that name is active. A matching pin proceeds, and so does no
pin with no live unit. Every refusal is about identity: acting on a basename
collision would stop another repository's pod or delete its HOME.

A pod name becomes the pod's home directory, its env file and the branch
`feat/<name>`. The verbs that create a pod's state, `pod up` and `pod provision`,
check it with `validate_new_name`: on every host it also refuses a name whose
lower-cased part before the first dot is a Windows device stem
(`constants.WINDOWS_DEVICE_STEMS`: `nul`, `con`, `com1`, ...), with the same
`invalid pod name` error, before the user-bus check or the worktree lookup. The
verbs on an existing pod keep `validate_name`, so a pod made under such a name
earlier can still be stopped, restarted and pruned.

A missing checkout is attributed only by git's retained worktree record for this
repository. `repository._find_retained_worktree_path` includes a `prunable`
record that normal discovery omits. When no record names the worktree, the agent
surface refuses and the CLI `kirocrew pod down <name>` remains the remedy.

For a retained record, `_pod_down` runs `pod down <name> --json --expect-checkout
<recorded path> --expect-missing`. The CLI re-reads the pin under the pod's name lock
and refuses unless it still matches the retained path, and it refuses when that path
is back on disk, because a new pod may own the name. Pin attribution and teardown are
one hold of that lock, so a same-name pod cannot be accepted between the ownership
decision and the stop. `up` requires a discovered checkout and never takes this
missing-checkout path.

### Pod HOME reclamation on worktree removal

Removing a worktree reclaims the isolated `KIROCREW_HOME` of that worktree's pod
whether or not the pod is still running, because a stopped pod still owns its
HOME and this is the last moment anything can attribute that directory to this
checkout — afterwards the per-pod env pin naming it is gone and only a bulk
`pod prune` could find it. Reclaiming only a LIVE unit would therefore reclaim
nothing on the ordinary path: the operator stops the pod when testing ends and
prunes days later once the PR merges, so the unit is inactive by then and every
removal stranded a full isolated HOME (a per-instance embedding-model copy
dominates its size).

Which directories qualify is the pod CLI's answer, not a bare directory probe. One
`pod ls --json --orphans` (`_stop_or_reclaim_pod`) says whether a pod runs under the
name and lists every HOME left with no running pod and no installed definition
(`runtime.left_behind_homes`, so links are skipped and, on macOS, a name whose
per-pod plist exists counts as installed), each with `unused`: on systemd a HOME whose
`gateway.lock` a gateway holds, or that a process has open, is not unused, and on
launchd and Task Scheduler every listed HOME is. That listing keys on the pod root,
liveness and the installed definition and never on the checkout pin, so attribution
is not its job.

Attribution and teardown are ONE locked transaction, and it is the CLI's. Every stop
and reclaim is one `pod down <name> --json --expect-checkout <path>`: the CLI compares
the pin with this checkout and tears down in one hold of the pod's name lock, so a
`pod up` from another checkout cannot claim the name in between. Splitting those
halves is what the lock exists to prevent: pod identities are global basenames, so
between an ownership check in one process and a teardown in another, a concurrent
`pod up` from a DIFFERENT checkout could claim the same name and the teardown would
stop that pod and delete its isolated HOME. Only the `stopped` and `reclaimed`
outcomes are acted on.

- **A pod runs under the name.** `pod down` stops it. A pin refusal
  (`expect_checkout`) refuses the removal, and so does `handed_over`; every other
  outcome that is not done refuses as a failed shutdown. A stop that is done is then
  rechecked with `pod ls --json`, and a pod still listed refuses
  (`pod still active after shutdown`).
- **A HOME is left behind.** A row that is not `unused` refuses the removal: what uses
  it runs outside the unit (a gateway started by hand, say) and may be serving from
  this checkout. An `unused` one gets `pod down`. A pin refusal whose pin is absent,
  unset or pinned to another checkout leaves that HOME in place with a WARNING and
  goes on with the removal, because it is not this checkout's to delete and the
  listing already saw nothing using it. An unreadable pin, a stop that did not
  complete, or `handed_over` refuses.
- **No row names the name.** Nothing is left to reclaim, and the removal goes on.
- **The HOMEs left behind cannot be listed** (the `--orphans` call was refused, so
  the listing fell back to a plain `pod ls --json`). `_reclaim_unlisted` logs a
  WARNING that points at `pod ls --orphans` and `pod prune`. A HOME path from
  `pod status --json` that is provably not there is nothing to reclaim; any other
  gets `pod down`, which on systemd refuses to delete a HOME it sees in use, and
  anything but `stopped` or `reclaimed` refuses the removal, a pin refusal included.

`handed_over` is a REFUSAL, not a success: a new pod holds the name, which checkout
it belongs to is unknowable here, and it may be running out of the very worktree
about to be deleted. The post-stop liveness recheck is not a substitute, since it can
miss a unit that is still bootstrapping.

The result reports the two outcomes separately: `stopped_pod` for a unit that was
running, `reclaimed_pod_home` for a HOME reclaimed with nothing running.

Two failure directions are deliberately different. A **liveness** check that cannot
run fails CLOSED and refuses the removal, because it guards against deleting a
checkout out from under a running pod: the pre-gate's `pod status --json`, a listing
or a `pod down` that gave no answer, and a teardown that raised mid-flight (a stop
that timed out against a still-activating unit) all refuse. A **reclamation** step
whose answer says only that a HOME is not this checkout's degrades to a named
leftover rather than turning a lost directory into a lost removal. When
`pod status --json` reports the pod backend provably absent (`backend_present:
false`) and the unit is not up, the HOME is left in place on purpose, since liveness
is then unprovable and deleting a HOME that may belong to a live gateway is the one
outcome teardown must never risk; the path is logged at WARNING with the `pod down`
verb that reclaims it, so the residue is visible instead of silent. An absent backend
with the unit up refuses. Under the git mutation lock the removal re-checks with
`pod status --json` and, when the backend is present, `pod ls --json`, and refuses a
pod that became active again.

### Provisioning Dependency Install

`provision.ensure_venv` and `provision.build_dist` install the dependencies each
step needs before using them, so provisioning a **fresh** worktree (no
`.venv`, no gitignored `website/node_modules`) does not fail on missing tools:

- **venv (`ensure_venv`)** — builds with `python -m venv` + pip by default.
  When `KIROCREW_PROVISION_USE_UV` is truthy (opt-in; the default flip is
  Phase 2 of [the shared-dependency-cache RFC](../../request-for-change/rfc-shared-dependency-cache.md),
  whose entry conditions are that RFC accepted with a non-draft status and
  Phase 1 exercised beyond the author's host) and `_find_uv` locates `uv`
  (`kiro_crew.env.resolve_uv`: `uv.find_uv_bin()` from the declared `uv` wheel
  first, then `PATH` — the one ladder the backend SDK's `uv_executable` answers),
  it runs
  `uv venv --seed --allow-existing --link-mode clone --python <py3.12> .venv` then `uv pip install --link-mode clone
  --python .venv/bin/python --project <checkout> --editable <checkout> --group
  dev`. `--seed` keeps `pip` in the venv (uv omits it by default) so `make
  backend` and ad-hoc `.venv/bin/pip` keep working on a pod-provisioned
  worktree. The explicit clone link-mode is what makes every worktree venv share
  one global wheel cache (`uv cache dir`) by copy-on-write reflink — ~10 MB of
  unique disk and ~10 s per worktree instead of ~400 MB and ~1 min on XFS with
  reflink, btrfs, APFS or ReFS; on a filesystem without reflink uv falls back to
  a plain copy, so the disk saving is lost but the speed is kept. A write to a
  cloned file copies its block, so an edit in one venv never reaches the cache
  or a sibling venv (hardlink mode, which shares the inode, was rejected for
  exactly that reason). `--project` pins `--group` to the worktree's
  `pyproject.toml` regardless of the caller's cwd (the Dev Fleet backend and a
  login shell provision from different directories). If uv cannot be located or its install exits nonzero,
  the pip path runs over the existing
  `.venv` as-is — nothing is deleted, so two provisioners racing on one
  checkout (CLI and Dev Fleet) cannot remove each other's finished venv, and
  `python -m venv` takes over a half-built directory exactly as it already does
  after an interrupted pip run. The pip path is unchanged: after `python -m venv`, upgrades pip, then runs
  `pip install --editable <checkout> --group dev` so the PEP 735 `dev`
  dependency-group (pytest, flake8, isort, mypy, …) is present and the build
  gate can run inside the pod venv. `pip --group` needs pip
  ≥ 25.1; if the command exits nonzero (older pip) it falls back to a
  runtime-only `pip install --editable <checkout>` and `_say`s a warning that
  dev tools were skipped — provisioning never hard-fails just because the dev
  extras could not be installed. Design record:
  [Shared Dependency Cache for Worktrees](../../request-for-change/rfc-shared-dependency-cache.md).
- **dist (`build_dist`)** — before `npm run build`, calls
  `ensure_node_modules(website)`: if `website/node_modules/.bin/tsc` is missing
  or its provenance stamp no longer matches `website/package-lock.json`, it runs `npm ci` (falling back to a NON-MUTATING `npm install
  --no-package-lock` on lockfile drift — the flag keeps the fallback from
  rewriting the tracked `website/package-lock.json`, so provisioning never
  dirties the worktree), otherwise
  it skips (fast idempotent path). Without this, a fresh worktree's `npm run
  build` dies with `tsc: command not found`.

### Pod Unit Self-Heal

The unit template is written once by `pod install`, so a machine keeps whatever it
installed. On `pod up`, the pod CLI re-renders it when the installed unit is one this
build will not boot:

1. Detects a stale unit via `unit.unit_is_current(cfg)`, which fails on any of three
   triggers:
   - the baked `ExecStart` binary no longer exists — `unit.unit_exec_ok(cfg)` reads the
     unit file and checks `os.access(exe, os.X_OK)` on the baked path (typically the
     worktree it resolved into was pruned)
   - the unit carries a directive this build has removed (`unit._REMOVED_DIRECTIVES`,
     currently `ExecStopPost=` — see the pod module's teardown section)
   - the unit lacks a directive this build requires (`unit._REQUIRED_DIRECTIVES`,
     currently `RestartPreventExitStatus=`, which makes a boot refusal terminal,
     `LimitCORE=`, which keeps a crashed pod from waiting minutes on its core file,
     and `TimeoutStopSec=`, which bounds a stop; see *Pod stop timeout*)
2. Re-renders the unit with a currently-valid binary (`unit.install_unit(cfg)`)
3. Runs `daemon-reload`
4. Audits the self-heal event
5. Proceeds to start the pod normally

The first trigger prevents the permanent EXEC 203 failure loop that occurs when
worktrees are pruned after the unit was installed. The second is the upgrade path: a
unit installed by an older build would otherwise keep a teardown hook that races the
pod's own subprocesses and wipes the HOME on the stop half of a `Restart=`, and it
would keep doing so until someone reinstalled by hand.

### Pod stop timeout

`systemctl --user stop` returns when the stop job ends, so every wait above it must
outlast what systemd may take. The unit sets `TimeoutStopSec` to
`pod.config.POD_STOP_TIMEOUT_SECS`, the live gateway unit's shutdown budget
(`gateway_shutdown_budget.TOTAL_SHUTDOWN_BUDGET_SECS`). systemd allows that long for
SIGTERM and again for the SIGKILL after it, so `halt_pod` and `stop_pod` wait
`SYSTEMCTL_STOP_WAIT_SECS` (twice that, plus a margin). Every `kirocrew pod down` Dev
Fleet runs (`_pod_down`, a removal's teardown, and the stop of a pod that booted
another checkout) gets `_POD_DOWN_TIMEOUT_SECS`, which adds the wait for the pod's lock
while a `ctx.pods` read or mint holds it (`pods_sdk.HOLD_BUDGET_SECS`), the unit
refresh, the cgroup drain and the CLI start. The `pod_down` tool's declared
`timeoutSeconds` (180) is above that, so the gateway's bound fires first and names the
cause. A shorter wait reports a pod
that is still stopping as a failed `pod down`. Before stopping, `halt_pod` and
`stop_pod` re-render and reload a stale installed unit even when no teardown hook is
loaded, so required directives such as `TimeoutStopSec=` apply to the stop, and
refuse to stop if that refresh fails.

## Background Tasks

- **Status refresher** (`_status_refresher`) — runs every 60s, fetches origin + refreshes
  fleet cache. Started via `dev_fleet_startup` on app startup.
- **Auto-prune reaper** (`_auto_prune_reaper`) — opt-in background loop that removes
  merged worktrees on a timer, reusing the manual-prune verdict (`_prune_candidates`,
  filtered to `code == "merged"` only — the stale-empty class stays manual) and
  `_worktree_remove` guards (stops the pod first, squash-safe OID race guard, never
  force). Disabled by default; enable via `dev_fleet.auto_prune.enabled: true`
  (a **literal boolean** — a truthy string like `"false"` does NOT arm it) with
  optional `interval_secs` (floored at 300s, default 3600s), re-read each cycle
  so it toggles live
  without a restart. Cycles that remove or fail anything are SEL-audited under
  `dev_fleet_auto_prune`. Cancelled on `dev_fleet_cleanup`.
- **Fleet cache** — 10s TTL. Cold requests block on fresh data; warm requests serve stale
  and background-refresh. Concurrent rebuilds (the background revalidate plus any number
  of `?fresh=1` requests sent before it begins) coalesce onto a single in-flight build,
  so a rebuild costs at most one batched PR lookup per `_PR_BATCH_HEADS` stale
  branches, plus one `gh pr list` per branch the batch did not answer. A successful
  `_worktree_remove` evicts that worktree from the cached snapshot and zeroes the
  timestamp, so the next response stops listing a removed worktree without waiting for
  a rebuild. An eviction also tombstones the
  name against an eviction counter: a rebuild that started before the removal still read the
  worktree from git, so it re-applies any eviction recorded after it began rather than
  storing a snapshot that would resurrect the row. Tombstones are reaped by the first build
  that started after them, so a worktree later re-created under the same name is not hidden.
  The dashboard refreshes with
  `?fresh=1` after every mutating action (and on the Refresh item of the toolbar's More
  actions menu) so it never
  renders the pre-mutation snapshot. So a `?fresh=1` request joins only a build that
  has not begun reading (`_FLEET_INFLIGHT_BEGUN`). A build that began earlier read git
  and the pods before the action finished: the request lets it land and answers from a
  build that starts after it (`_fleet_refresh(after_action=True)`). The cold first load,
  the startup warm build and the status refresher still join any build in flight.

## Async Runs

Long-running operations (sync, provision) are tracked via `_RUNS` dict with:
- Streamed stdout (last 500 lines kept **server-side**)
- Watchdog deadline (30 min default, configurable via `_RUN_DEADLINE_S`)
- Status: `running` → `done` | `timeout`

On deadline expiry the run's whole process tree is reaped, in two steps. The
spawned CLI gets its own process group, so a single `killpg` covers it and its
ordinary children (pip, git, npm). That is not sufficient on its own: build
tooling spawns grandchildren into *new sessions*, which sit in a different
process group and survive a group kill. So descendants are enumerated **before**
any signal is sent — killing reparents survivors to init and erases the PPID
links that identify them — and each survivor is then killed via its own tree
kill, so a nested group (npm → vite) goes down with it.

This matters beyond tidiness: an escaped `npm run build` keeps rewriting
`website/dist` after the run is reported dead, and its staging lock died with
the process that held it. A later sync would then stage a bundle a live writer
is still mutating, and the completeness check cannot detect it — that check only
resolves `/assets/` references reachable from `index.html`, while the
lazy-loaded chunks such a writer is mid-write on are unreachable from it.

Clients poll `/apps/dev-fleet/api/run?id=<run_id>` for progress. The endpoint
returns only the **last 60 lines** of `run.output` (a sliding tail window), not
the full server-side 500-line buffer — see the accumulation note below.

### Provision progress UX (frontend)

A worktree being provisioned renders an inline **stepper strip** spanning the
row's right columns (mirroring the main-row Pull+Build stepper): spinner +
`Provisioning` label + a coarse phase tag (`venv`/`dist`, derived from
provision.py's `[provision] creating venv …` / `[provision] building dist …`
markers) + the last output line + elapsed time + a `log ▾`/`log ▴` toggle. The
toggle expands a `<pre>` panel under the row showing the accumulated log
(auto-scrolled while streaming).

**Log accumulation (what "full log" actually means).** The `/run` endpoint only
returns the last 60 output lines per poll, so a long provision scrolls early
lines out of that window. The client therefore **accumulates** windows rather
than replacing state each poll: `mergeLogWindow(buffer, window)` finds the
longest suffix of the running buffer that is also a prefix of the newly polled
window and appends only the non-overlapping remainder. This reconstructs the
full stream across the normal case where the window advances by fewer than 60
lines between two ~2s polls. **Honest limitation:** output that scrolls more
than a full 60-line window between two polls (extremely fast-scrolling bursts)
has no overlap to anchor on and those intermediate lines are lost. When that
happens (zero overlap against a non-empty buffer), the client inserts a visible
`[… lines missed …]` marker line into the panel so the transcript never
silently overstates its completeness — the panel is the best client-side
reconstruction plus an explicit gap signal, not a guaranteed-complete
transcript. A guaranteed-complete log would need a `since=<index>` cursor or a
raised tail on `/run`.

**Reattach on button-click (single-flight).** The provision endpoint is
single-flighted per checkout: if a provision is already running it replies
`{ok:false, error:"provision already running", run_id:<in-flight rid>}`. The
frontend treats **any** response carrying a `run_id` as a run to attach to and
resumes polling it — it does **not** render a failure. Only a response with no
`run_id` is a genuine "failed to start". This makes a second Provision click
during an in-flight build reattach to the live run instead of showing a false
red state.

**Failure persistence:** on failure/timeout the run is **not** cleared — the
strip shows a red `✕ Provision failed (exit N)` label with the log
auto-expanded, and both persist until the user clicks the dismiss `×`
(dismiss also refreshes the fleet). The notice's message is the failing step's
stderr tail, read from the same `::steperr::<idx>::<line>` markers the sync
runner emits (`provision.py::_run` pipes each step's two streams, relays both
to stderr line by line, and `_fail` re-emits the stderr tail of the step whose
failure ENDED provisioning — a recovered failure such as `npm ci` falling back
to `npm install` is log text only). The last output line is the fallback, for a
gateway whose provision emits no markers. See "When there is no reserved code"
below for why the last line alone names a progress line; the same relay, the
same byte-derived read cap, and the same marker filtering in the log panel
apply to both runners. On success it flashes a green
`✓ Provisioned` briefly, then clears (the fleet refetch flips the row to its
built state).

**Reattach after a page reload (server-backed).** Each `/fleet` worktree entry
carries a `provision_run_id` while that checkout's provision run is still
executing or after it finished unsuccessfully (mirroring `sync_run_id`).
Successful and registry-evicted runs are omitted — there is nothing to
reattach to. On mount the page fetches `/run?id=<rid>` for each exposed id: a
running run resumes polling into the stepper (accumulating the log window as
usual), and a failed run restores the persisted red failure state with its log
auto-expanded. Reattached and locally-started runs are deduped by run id, so a
fleet refetch never starts a second poll loop for a run already being tracked.
The dismiss `×` posts the worktree name and run id to the server before clearing
the local strip. The server removes the persisted id only when it still matches
that terminal run; a stale dismiss cannot clear a newer provision, and a running
provision cannot be dismissed. A successful response therefore survives reload.

## Action narration (restart + sync feedback)

Dev Fleet's two slowest actions — **Restart Gateway** and **Sync (Pull+Build)** —
narrate their progress so users don't read them as hung and fire them again. A
duplicate Restart Gateway causes a second real ~10s gateway outage.

### Restart identity handshake

Restart is the dashboard's `POST /api/restart`, which answers `{"ok": true, "status":
"restarting"}` before it drains running work and re-execs the gateway, so success does
not mean the new gateway is serving yet. A real cutover (`POST
/api/gateway/live-target/cutover`) answers once the platform manager accepts its restart:
Linux schedules detached `systemd-run`; macOS sends `launchctl kill TERM
gui/<uid>/<label>` once the installed and loaded restart contracts check current.

To close that gap the page waits for a new **start identity**: the cutover captures it
BEFORE scheduling the restart and returns it, and for `POST /api/restart`, which names
none, the page reads it from the backend's `/api/health` first:

- **Identity is manager-specific.** systemd uses
  `ExecMainStartTimestampMonotonic`; launchd uses the loaded job PID. Both change
  when the replacement main process starts. On a host with NO drivable manager
  (the foreground last resort below) the identity is the pid the gateway records
  in its `run/gateway-<port>.pid` sidecar — written before readiness is
  published, rewritten by the replacement, and consumed by the same
  changed-identity comparison unchanged.
- The current identity is reported on the proxied **`/api/health`** route
  (`{status, start_id}`), and the dashboard polls
  **`/apps/dev-fleet/api/health`**, because the gateway proxies only
  `/apps/dev-fleet/api/*` to the backend. The bare `/health` is liveness only
  (`{status}`): it stays HMAC-exempt for the gateway's internal 15 s liveness
  poll and reads nothing from the service manager, because each identity read
  can spawn two `systemctl` scopes. `/api/health` reads the identity from the
  `service` object of core's `GET /api/gateway/live-target` (`live._gateway_start_id`),
  through the backend's pointer broker and its cached answer, never a fresh read:
  a restart's successor reaps every app backend, so the backend that answers after
  one starts with no cache and reads the new identity, while the old one can only
  report the old identity. Behind that route the gateway reads the identity through
  `gateway_cutover.service._cached_gateway_start_id`: concurrent requests share one
  in-flight read, and a finished read (a stamp, or `null`, also for a read that
  raised) is reused for 2 s. The handshake polls about every 2 s, so that reuse
  delays recovery by at most one poll. Core's cutover calls the uncached
  `_gateway_start_id` right before the bounce. The gateway is treated as
  recovered ONLY when the reported `start_id`
  DIFFERS from the one captured before the restart. A 200 from the old process
  still winding down returns the SAME identity and is correctly NOT counted as
  recovered.
- **None-safe degrade.** An absent/zero systemd stamp or absent launchd PID
  yields `start_id: null`; the frontend then reloads on the first reachable
  response instead of waiting forever.
- **A reachable 404 counts as recovery.** Cutting over to a worktree whose
  dev-fleet backend predates `/api/health` leaves that route answering 404
  permanently, so its `start_id` can never appear and waiting for one would burn
  the whole timeout. A 404 during the handshake still proves a gateway IS serving
  us, so it is treated as recovered and the page reloads into it. (A backend that
  is not up at all fails differently — the proxy answers 502, or the fetch
  rejects — so this rule does not fire while the new process is still starting.)
- **Make Live reuses the same handshake** — a cutover is a restart into
  different code with the identical early-200 hazard, so a real cutover returns
  the pre-restart `start_id` and the UI recovers on an identity change.
- **A restart in place keeps its identity.** `POST /api/restart` re-execs the
  gateway in place, which keeps the systemd main-process stamp and the run-marker
  pid, so the page may never see a different one. The dashboard reloads the tab
  itself instead: the restart pushes its `restarting` step, which arms the tab's
  reload on the next reconnect. The page's 60 s timeout stays the fallback.

### Completed-cutover Undo banner

After the reloaded fleet proves the pointer target is the checkout actually
running, `undo_target` exposes the validated, still-discovered
`previous_checkout`. The page renders a persistent success banner naming the
current checkout and a **Switch back to `<previous>`** button. The inverse action opens a confirmation
that names the destination and accurately distinguishes an automatic restart
from a staged/manual one, then posts `{path, undo: true}` through the same Make
Live transaction and restart handshake.

The banner is deliberately absent while a pointer is staged but not running:
**Cancel staged cutover** is the inverse in that state, while Undo is the inverse
of a completed cutover. Dismissing the banner stores its current
`current→previous` pair in per-tab `sessionStorage`, so page reloads and Dev Fleet
revisits keep that pair hidden. The stored pair is spent as soon as a loaded fleet
payload reports a different pair or none at all, so a later Make Live is visible
even when it recreates the very same pair (feature → main dismissed, back to main,
the same feature live again). A successful Undo consumes `previous_checkout`, so the reloaded page has
no accidental redo banner.

### Restarting UI state

While the handshake runs, the frontend holds an explicit **"Restarting —
reconnecting"** full-screen state and disables Restart / Pull+Build / Make Live
so the slow window cannot be re-fired. The poll is bounded (`RESTART_TIMEOUT_MS`,
60s); on timeout it surfaces an actionable error ("reload manually / check
`kirocrew logs`") instead of spinning forever.

**The lockout starts before the overlay does.** The restarting flag only goes
true once the cutover POST has *returned*, but that request is itself what
writes the live-target pointer and issues the restart — a Restart fired inside
that window can tear the gateway down between the pointer write and the restart,
leaving a stale process running against the new pointer. Every global action
predicate therefore also honours an in-flight cutover on ANY worktree row (the
busy flag is per-worktree; the hazard is process-wide).

### Sync single-flight + step narration

`POST /apps/dev-fleet/api/sync` is single-flight: a second concurrent request is
refused with **HTTP 409** (`{"ok": false, "error": "sync already running",
"run_id": …}`) rather than launching a second ~90s fetch → Verify dependencies → merge → pip
install → npm ci → npm build + stage. That refusal is a **state to act on, not a failure
to report**: the body names the run already in flight, and the client attaches
its progress stepper to that run. A second press is a user who cannot see the
sync, so reporting an error would leave them exactly where they started —
without progress, and with the button still inviting a third press. Because the
API client throws on any non-2xx, this path is reachable only through the
error branch, and the `run_id` reaches it via the parsed body carried on the
thrown error, never as a returned body.

The run script emits a
`::step::<idx>::<label>` marker per
step; the run worker records BOTH the authoritative step index and its **label**
onto the run entry (`step` / `step_label`), so `/run` can name the CURRENT step
even after the marker scrolls out of the 60-line output tail window. The
frontend shows that label beside the "Syncing" spinner. This reuses the
existing `_RUNS` / `::step::` / `/run` run-tracking mechanism — the same channel
the provision log panel uses — rather than adding a second one.

`sync_run_id` — the pointer a freshly-mounted page reattaches that stepper to —
and each row's `provision_run_id` are read at **request time** and overlaid onto
the fleet payload, not taken from the cached snapshot. `_FLEET_CACHE` is
stale-while-revalidate, so a pointer baked into the snapshot made a run started
after that build invisible for a full cache cycle plus a rebuild, which is the
same "no progress, press it again" trap from the other end. Both are in-memory
reads (a module global; a dict copy plus `_RUNS` lookups), so paying for them per
request is cheap. `_build_fleet` deliberately does **not** write them: one owner,
so no reader of `_FLEET_CACHE` can pick up a frozen id. The overlay is
authoritative rather than a fill-in — a provision that finished after the
snapshot has no reattachable run, so its pointer must read null instead of the id
a build-time write would have frozen. It copies the snapshot and its rows rather
than writing through them — the cached objects are shared with every other
in-flight request.

Note the two refusal conventions this leaves in place: sync refuses with 409 and
a thrown body, provision refuses with 200 and `ok: false`. Only sync's needs a
caller-side normalizer, because only a thrown error bypasses the returned-body
branch. Unifying them is a separate change; nothing here adds a second
normalizer.

Sync progress is reported as **indeterminate** — a spinner, the current step
label and elapsed time — and never as a percentage. The step index is a poor
basis for one: the steps (six on a full sync, fewer when the frontend half is
suppressed) differ in duration by more than an order of
magnitude and shift with network and cache state, so a step-derived bar sits in
one band for most of the run and then jumps, which reads as a stall. The
spinner's `role="progressbar"` carries no `aria-valuenow`, which is the ARIA
form for "in progress, amount unknown".

The whole FRONTEND half of the sync — `npm ci` and `npm build + stage` — is
**skipped on an edition checkout** (`frontend.edition_configured()`). The build
runs under `_build_env()`, whose allowlist drops `KIROCREW_EDITION_DIR` and
`KIROCREW_ALLOW_EDITION`, so on an edition composition root it can only compile
the STOCK SPA; staging that would silently replace the edition dashboard with
upstream's. Skipping is what makes it safe, and it costs an edition nothing —
the only artifact this path could produce for it is a bundle it must never
serve.

`_build_env()` forwards `NPM_CONFIG_REGISTRY` from the gateway's environment to
the dependency preflight and `npm ci` only when its value is a bare `http` or
`https` URL with no userinfo, query, fragment or whitespace
(`_sanitized_npm_registry_env`). Any other value drops the key silently (fail
closed), because URL syntax can carry a credential. Credential keys are never
forwarded.

**The frontend half is also suppressed on a backend-only sync — one whose
incoming ref changes nothing under `website/`.** Both `npm ci` and `npm build +
stage` are then work with no output: no new lockfile to install, no new source to
build, and the staged bundle is already the current one. The decision is made by
the `Verify dependencies` preflight, the one step that runs after `fetch` has
pinned the incoming ref and before `merge` makes the worktree equal to it — the
only point where "does the incoming ref touch the frontend?" has a correct answer.
It cannot be decided when the step list is assembled, because the per-PID sync ref
is not written until fetch runs; on a long-lived gateway's second sync it would
still point at the prior tip. The preflight signals the verdict by exiting a
reserved code (`EXIT_FRONTEND_SKIP`, 48) that the runner trusts ONLY from the
preflight's own label — a worktree-run step exiting the same code is demoted to a
plain failure, so it cannot forge a "skip the build". The runner then suppresses
the two frontend steps whole, transaction included: a suppressed `npm ci` must not
enter the `node_modules` transaction, whose move-aside-then-drop-backup on a no-op
exit would delete the tree.

The suppression fires only when ALL of these hold together, so the tree that
produced the staged bundle and the tree now on disk are provably identical across
tracked files, untracked files, and installed packages:

1. the incoming ref changes nothing under `website/` (the tracked `git diff` the
   probe skip already computes);
2. the working subtree is clean INCLUDING untracked files (`git status
   --porcelain --untracked-files=normal -- website` empty) — the same check the
   fingerprint is STAMPED behind, re-checked before it is TRUSTED, so an untracked
   `website/` file added between build and skip cannot ride through;
3. `node_modules` is complete against the lockfile (`npm ls --all` exits 0, or
   its only problems are `invalid` packages their parent declares optional: the
   nested platform build `npm ci` skips for this host resolves to a hoisted copy
   of another version), which closes the partial-tree residual a bare
   "populated" check would leave;
4. a build-source fingerprint — the git tree id of `website/` stamped beside the
   staged bundle on the last successful build, and only when that build's tree was
   clean — equals the incoming ref's `website/` tree.

Any single failure, or any uncertainty (missing or failing `git`/`npm`, a
timeout), returns "run", so the unknown case always rebuilds; the suppression
cannot hold while a rebuild is owed.

**Declared bound: this is a skip optimisation, so it has an inherent
check-then-skip window.** The preflight decides before the merge, the runner
suppresses after it, and the fingerprint is read right after the build; a tree
changed by a concurrent writer in between yields a STALE build, never a wrong or
corrupt one. This is the defining window of every build cache — closing it
completely would need a lock held across the whole build, which destroys the
~28 s the suppression saves. The worst outcome is a stale build on the operator's
OWN checkout, rebuilt by re-running Pull + Build: no data lost, nothing corrupted,
and whoever changed the tree mid-sync is who sees the result. The window is kept
as narrow as it cheaply can be without a lock — the cleanliness check and the
tree-id read run back-to-back under the staging lock, and the preflight runs
immediately before the merge.

The final **npm build + stage** step builds the frontend and stages `website/dist`
as the served `src/kiro_crew/static/dist` under the Dev Fleet backend's OWN interpreter, with
the target repo passed as an argument. Resolving the helper from the target
instead would make the step's very existence contingent on the pulled revision
already carrying it, so an older target would turn the whole Pull+Build into an
ImportError. It is not cosmetic. On a source install `static/dist` is a *link*
to `website/dist` (`ensure_dev_dist_symlink`), and the gateway resolves
`static/dist` on every request — `index.html`, the PWA files, the stale-asset
watchdog and every build route (`/assets`, `/sprites`, `/fonts`, `/vendor`,
`/app-assets`), which are registered whether or not a build exists yet. App
window entries are enumerated when the gateway starts and each is then resolved
per request; a window entry first built after start needs a restart. So
whatever `static/dist` names is what is served, on a running gateway too, and
staging only ever switches it by re-pointing the link:

- A stock build that publishes atomically is served through the dev link to
  `website/dist`, kept if it is there and made otherwise, whatever occupied
  `static/dist` before. No Vite build except `--watch` or one into a mount-point
  outDir empties `website/dist` in place: every other build writes a scratch
  sibling and publishes it by rename once it has succeeded
  (`website/scripts/publish-dist.mjs` explains the mechanism), so on a source
  install this step copies nothing.
- Anything else — an edition bundle, an older target revision whose build still
  writes `website/dist` in place — is copied into a fresh, never-rewritten
  `static/.dist.<id>`, and `static/dist` is re-pointed at the copy. Before an
  in-place build runs under the dev link, the served bundle is moved to such a
  copy first, so the build cannot empty what is served. Each copy carries its
  own `.gitignore` of `*`, so a target whose `.gitignore` predates these names
  still reads clean.

On POSIX the re-point is one `rename` of a link over a link. On Windows a
junction cannot be renamed over another, so the old one is removed first; that
touches no tree, so no open handle refuses it. The link's target is always
absolute. Copies `static/dist` does not serve are swept under the staging lock, matched to
the served one by file identity rather than path spelling, and nothing is swept
while `static/dist` is a link that resolves nowhere. A `static/dist` that is still
a real directory is renamed aside once when the first stage replaces it with the
link (copied aside and removed instead where an overlay filesystem refuses to
rename a directory from a lower image layer); a gateway already running then,
one whose build routes were resolved from that directory at start, answers 404
for the build until it restarts, and the
stage log says to restart it. The same holds on every re-stage of an older target
revision that builds in place: its gateway resolved the copy it started on, which
the re-stage sweeps, so the stage log says to restart that gateway too. The run script stops at the first non-zero step,
so a build or staging failure fails the sync rather than reporting success.

### Dependency preflight and the `node_modules` transaction

`npm ci` deletes `node_modules` before it installs, so without a guard a registry
refusal leaves the checkout with an emptied tree, a stale bundle against new backend code,
and no way back that did not need the registry that was unavailable. Two
independent triggers recur: a private-registry token that expires on a clock, and
a curated mirror that blocks a version the lockfile pins.

**The symptom is handled as a transaction.** The `npm ci` step carries `stash`
metadata; the generated runner moves the tree aside before the step, restores it
on any non-zero outcome, and drops the backup on success. On Windows the move
aside is retried while another process holds a file in the tree open (10 attempts,
0.05 s apart, the window of `atomic_write.rename_with_retry`); a longer hold still
raises with the tree in place. This lives in the runner
because the runner is fail-fast — anything scheduled *after* a failed step never
runs, which is precisely the case that needs the restore. When a tree **and** a
leftover backup are both present the state is genuinely ambiguous (killed during
the install leaves a partial tree plus the good backup; killed during the success
cleanup leaves the good tree plus a half-deleted one, and nothing on disk tells
them apart), so the runner stops and touches neither, naming both paths.

**The cause is handled by a `Verify dependencies` step between `fetch` and
`merge`.** It runs a real script-free `npm ci` in a scratch directory against the
incoming lockfile, read from the fetched ref rather than the working tree. The
position is the mechanism: the lockfile is knowable as soon as fetch lands, fetch
moves only refs, so refusing there costs nothing and needs no rollback. It is not
an auth check — retrieval is integrity-addressed, so an auth probe fails while the
install it guards would have succeeded.

Fetch, probe and merge consume ONE commit. `<remote>/<base branch>` cannot serve
for that: it is mutable, and the status refresher re-fetches it every
`_NET_REFRESH_S` seconds in the same process, so with a real install between them
the probe could certify a revision the merge does not install. The fetch step also
writes the tip it brought to a per-process ref (`refs/kirocrew/sync-base-<pid>`),
which the refresher never touches; `_prune_dead_sync_base_refs` collects refs left
by gateway processes that are gone, and leaves alone any whose PID is still alive.

The probe executes a **snapshot** of `npm_preflight.py` copied into an unguessable
`mkdtemp`, run with `-I`, never imported from the checkout. The module is
stdlib-only, so the copy needs no package context. Both halves matter: `-I` drops
the cwd from `sys.path`, and the snapshot means an editable install cannot make
the tree being synced supply the code doing the verifying.

**The install rehearsal happens on the CHECKOUT's filesystem, not in `TMPDIR`.**
`tempfile.mkdtemp()` with no `dir` takes `TMPDIR`, which on a default Linux host
is `/tmp` — commonly a memory-backed filesystem whose inode count is capped at
mount time and shared with every process on the box. A `node_modules` tree is tens
of thousands of files, so unrelated litter there can starve Pull + Build while
tens of gigabytes are still free, and the install is charged to RAM. Residency is
a correctness property before it is a capacity one: this step exists to *rehearse*
the real `npm ci`, and a rehearsal held on a filesystem with a different free-room
budget answers a different question — it can pass where the real step fails for
room, or fail where the real step would have succeeded. The scratch is taken from
the repo ROOT rather than `website/`, which is the same filesystem in any ordinary
checkout but keeps the directory outside both the frontend project `npm` resolves
config against and the subtree the backend-only skip decision reads.

**The repo root is used only where git hides the name.** The probe code ships with
the installed gateway while the ignore rule covering its scratch name is a commit
in the checkout's own history, so a fleet checkout parked on an older ref can run
this code with no rule for it — and a probe killed in that window leaves an
untracked directory in the checkout root, which reads as dirty and fail-closes
`Prune merged`. So `_scratch_name_is_ignored` asks `git check-ignore` about a
generated name and the repo hosts the scratch only on a yes. `git check-ignore` is
the oracle rather than a read of `.gitignore`, because ignore resolution spans
several files with precedence and negation. An unanswerable question — missing
git, a timeout, not a repo — is read as NOT ignored: being wrong that way costs a
rehearsal on `TMPDIR`, which is the step's previous behaviour, while the other way
costs a checkout that silently reads dirty.

**Being out of room is the verdict, never a reason to relocate.** A scratch
creation that fails for room says the filesystem the real install targets has
none, which is exactly the answer the step is there to produce; retrying somewhere
roomier would certify a filesystem the install never touches. Only conditions that
make the repo unusable as a host at all — missing, not writable, or not hiding the
name — fall back. "Out of room" covers `ENOSPC` and `EDQUOT` together, because a
per-user quota is how a managed host says the same thing, and the operator-facing
sentence names neither a single filesystem nor a single budget: the install writes
both the scratch and the package cache, which need not share a filesystem, and
each can exhaust bytes or file slots while the other looks healthy.

**A fallback pass discloses that it rehearsed the wrong filesystem.** A pass
earned in `TMPDIR` measured a room budget the real `npm ci` is not charged
against, so a bare pass would be the silent twin of the loud out-of-room refusal
this step exists to remove — the sync proceeds and the real install fails for room
after the merge. So `_make_scratch` returns a third value, the fallback reason or
`None`, and `probe` surfaces it on the pass `preflight:` line, which LEADS with
the same `incoming lockfile is installable` affirmation a faithful pass gets and
then appends the disclosure
(`incoming lockfile is installable; rehearsed in TMPDIR rather than the checkout's filesystem (<reason>)`)
— so the line still reads as a pass — without changing the verdict. The reasons are named apart because they merit different
attention: the checkout path does not exist, the checkout is not writable, the
checkout path could not be read (an `OSError` resolving it), the
checkout's git does not yet hide the scratch name (the ignore rule ships
separately from the probe code, so a checkout on an older ref has none — the one
reason that self-heals when the checkout advances), and the checkout refused the
directory with a non-out-of-room error. A repo-hosted pass keeps the generic line.

**Abandoned scratch directories are swept before a new one is created.** `probe`
removes its own in a `finally`, so what survives is a run that never reached it —
SIGKILL, an OOM kill, a reboot. `/tmp` was age-cleaned by the host; the checkout
root is cleaned by nobody and the name is git-ignored, so without a sweeper an
abandoned tree accumulates there invisibly. The sweep removes prefix-matching
directories older than `_SCRATCH_STALE_SECS` (6 h), runs whenever the repo *could*
host a scratch — including when the ignore gate then sends this probe to `TMPDIR`,
since litter from an earlier gateway build is what an un-ignored checkout needs
cleared — and is best-effort, because housekeeping must never be why a
verification does not happen. Ordering it before creation is what makes it a
remedy rather than hygiene: the room the litter holds is charged to the same
budgets the incoming install is measured against. It takes no lock, so the age
window is the concurrency guard, and the guard holds only while the window
exceeds every deadline the module declares. That comparison is not left to prose:
a test reads `probe`'s own default timeout and each fixed helper timeout out of
the source, charges one probe with all of them back to back, and requires
`_SCRATCH_STALE_SECS` to exceed that sum by a wide margin — 21600 s against
1320 s today. Raising a deadline, or adding a helper, without widening the window
fails that test rather than shipping a sweep that deletes a live probe's scratch.
The ownership marker cannot cover this case: a running probe's scratch is
genuinely marked and genuinely prefix-named, so age is the only thing that tells
it from litter.

**The generated runner itself carries `-I` too, and for the same reason.** `python
-c` puts the inherited cwd at `sys.path[0]`, ahead of the standard library, and
the cwd a module-style app backend hands down is the gateway's own source root —
which on the editable install Dev Fleet exists to manage *is* `<checkout>/src`,
the tree being synced. So the runner's own startup imports (`os`, `shutil`,
`subprocess`, `json`) resolve against that directory first, and the runner is the
one process here that is **not** sandbox-wrapped: only the step argvs go through
`sandboxed_spawn_argv`. Without `-I`, a `shutil.py` dropped in that directory runs
arbitrary code outside the per-step sandbox. The shadowing module only has to be
on disk when the runner *starts* — a revision an earlier sync already landed, or
anything an agent wrote in the checkout between syncs, is enough — so this is not
a race with the run's own merge. It is set on the interpreter rather than scrubbed
inside the script so it holds for the process's whole life, including any import
the runner grows later after a step has merged untrusted content. It costs
nothing: the script is stdlib-only by design, and the `-E`/`-s` that `-I` implies
remove env and user-site import sources it never uses. A mask from the sandbox
could not substitute — an app backend's `extra_hidden_dirs` is silently dropped by
`wrap_argv`'s nested passthrough (pinned in `test_sandbox_argv.py`), so it would
read as a control at the call site and enforce nothing.

**The install is skipped when the answer is already on disk.** Most syncs are
backend-only and change nothing under `website/`, so paying a full scratch install
to re-derive "is this lockfile installable" on every Pull + Build is cost without
information. `_install_already_proven` skips it, and only when BOTH hold: `git
diff --name-only <ref> -- website` is empty, meaning the incoming ref changes no
path under the frontend half at all, AND `website/node_modules` is populated (not
merely present — an interrupted `npm ci` leaves an empty directory, which proves
nothing). Without a tree there is no evidence, so a fresh checkout's first sync
still probes. Anything the comparison cannot answer — a failing or missing `git`,
a timeout — probes as well: the unknown case costs an install rather than a
guarantee.

A populated tree is evidence, not a verified install. On its own that would let a
partial tree — a prior frontend sync whose post-merge `npm ci` died partway,
leaving packages missing beside the merged lockfile — pass as "populated". For
the PROBE skip that residual is benign (the skip decides only whether this sync
pays for a rehearsal, so a refusal lands one step later rather than never, and the
transaction keeps the checkout consistent either way). For the frontend-STEP
suppression below it would not be benign, so that path does not rely on the
populated check alone — see the build-currency preconditions there.

The condition is the whole subtree rather than just `package-lock.json` /
`package.json` / `.npmrc`, and the difference is load-bearing. With those three
identical but frontend SOURCE changed, a skipped probe lets the merge land, and a
failing `npm ci` afterwards leaves the checkout with new source and the
previously-built bundle — the stale-bundle half of the very defect this section
exists to prevent. Requiring the entire subtree to be unchanged makes that
unreachable: with no frontend change there is no new bundle owed, so a failed sync
leaves the frontend byte-for-byte as it was.

What makes the skip safe rather than merely cheap is where a failure lands. Under
this condition the transaction above restores the tree on any non-zero step, the
lockfile it matches did not change, and neither did the source the bundle was
built from. A skipped probe can only leave a state a later `npm ci` fixes, never
one no revision produced. A skip is reported on the run's `preflight:` detail line
rather than the generic pass line, so it is visible in the log instead of
inferable from a missing pause.

**Failure causes reach the dashboard as an exit code, not as text.** The probe
exits with a reserved code (41-45) and the runner owns two more (46 ambiguous
tree, 47 restore failed); `npm_preflight.explain_exit` maps each to one
registry-neutral sentence at run completion, surfaced as `cause` on `/run` and
preferred by the UI over the last output line. Two properties keep it honest: a
reserved code arriving from any step OTHER than the probe is demoted to a plain
failure, because every other step runs worktree-controlled code that can exit any
number it likes; and only the sync run kind is stamped at all, since `_start_run`
is shared with `provision`, whose script enforces no such reservation.

**When there is no reserved code, the failure is named from the failing step's
stderr — never from the last output line.** Every step's stdout and stderr land
in ONE pipe (`_start_run` spawns the runner with `stderr=STDOUT`, and steps
inherit it), and a child block-buffers stdout to a pipe while writing stderr
unbuffered — so the stdout buffer flushes at process EXIT, *after* the
diagnostic. The stream order is therefore not evidence of what failed. A refused
`git merge --ff-only` demonstrates it exactly:

```
error: Your local changes to the following files would be overwritten by merge:
        config-baseline.json
Please commit your changes or stash them before you merge.
Aborting
Updating 2f9ed9724..bf09e50e5     <- stdout, flushed last
```

`run_step` therefore gives each step's stderr its own pipe, pumps it through to
stdout line by line (so the log and the live "current activity" line are
unchanged), and remembers its last `_STEPERR_TAIL` non-blank lines. When the step
fails, `run_steps` re-emits those as `::steperr::<idx>::<line>` markers, and the
UI's ladder is `cause` → the `::steperr::` block → the last output line. Both
marker families are filtered out of the log panel: the stderr lines already
appear there in their own order, so the markers would only duplicate the tail.
`pod/provision.py::_run` speaks the same protocol for the provision run (its
markers go to stderr, so a `pod up --json --provision` stdout stays pure JSON),
which is why one frontend helper, `syncFailureTail`, names both failures.

Order WITHIN each stream is preserved; order ACROSS the two is unspecified. The
child writes stdout straight to the inherited descriptor while the pump relays
stderr, so the two interleave by timing rather than by causality. That is the
premise of the change rather than a gap in it — a position in this stream was
never evidence of what failed, which is why the tail is labelled instead of
located.

**The pump reads with a cap, it does not iterate the handle.** A step runs
worktree-controlled code, so it can write a newline-free blob of any length, and
`for line in stream` would allocate the whole blob inside the runner — the
unbounded-read shape `test_jsonl_util.py::TestNoUnboundedHandleIteration`
refuses. `readline(_STEPERR_READ_CAP)` bounds every allocation instead: a longer
run arrives as cap-sized pieces, each forwarded, so splitting is the only effect and
the
blob is merely split across lines. The repo's own `jsonl_util` bounded readers
are unavailable here — this module is stdlib-only and executes from a snapshot by
path — so the bound is spelled with the stdlib.

**That cap is derived from the gateway's byte limit, not chosen.** The two ends
count different units: `readline` caps CHARACTERS because the stream is a text
wrapper, while the gateway reads this pipe with `asyncio.StreamReader.readline()`,
whose 64 KiB limit counts BYTES — and a line past it raises `LimitOverrunError`
there, whose handler reaps the whole process tree. A character encodes to at most
4 UTF-8 bytes and the pump appends one newline, so the cap is
`(_GATEWAY_LINE_BYTES - 1) // 4`. A round-number character cap would satisfy the
byte ceiling only for ASCII, and multibyte stderr — a non-ASCII checkout path, a
localized git message — is ordinary. `test_dev_fleet_sync_runner.py` asserts the
ENCODED length of every forwarded line, since an ASCII fixture cannot see the
gap. A remembered tail line is separately capped at `_STEPERR_LINE_CHARS`, because
the tail is rendered in a one-notice banner rather than in a log.

**The drain after the step exits is bounded too.** `pump.join` waits
`_STEPERR_DRAIN_S` and no longer. EOF on that pipe needs every writer gone, and a
GRANDCHILD inherits the write end — `npm` spawns several — so one survivor keeps
it open and EOF never arrives. An unbounded join would turn that survivor from a
cosmetic leak into a wedged Pull+Build, so late lines are dropped instead. What
that costs is precise: everything the STEP ITSELF wrote is relayed, since its
bytes are in the pipe by the time `wait()` returns; what can be dropped is output
written after the cutoff by something that outlived the step, which is the
survivor this bound exists for. A pump still alive after that join writes
`step pid=<n> exited rc=<rc>, output pipe still held`, and an interrupt that kills
and reaps the step writes `step pid=<n> killed on interrupt`, so a leftover can be
matched to its step. Neither line carries the command or its output.

**This runner is the SOLE writer to its stdout pipe, and that is what makes the
byte bound real.** Capping our own writes bounds nothing while a step also owns
the descriptor: it can emit a newline-free blob that prepends to a terminated
relay line, and the merged inter-newline run the gateway reads then exceeds
`_GATEWAY_LINE_BYTES` however tightly each writer capped itself — which raises in
the reader and reaps the process tree. So `run_step` pipes stdout as well as
stderr, relays each on its own pump, and every write in the module — both pumps
and every `::step::` / `::steperr::` / transaction line — goes through `emit`,
which holds one lock for the whole line. A step that deliberately interleaves
newline-free stdout blobs with terminated stderr lines produces 15 spliced lines
without that, which `test_concurrent_stdout_cannot_splice_a_relayed_line` pins by
mutation.

`run_step`'s docstring states the guarantees exhaustively, as four numbered
lines. Read them there rather than inferring them from prose here — sweeping
wording about the log being complete or in order is what made this paragraph wrong
twice.

`::steperr::` is a **label on a worktree-controlled stream, not a diagnosis.** It
never sets `lastIsCause`, so it renders as the raw tail it is — a step printing a
plausible sentence to stderr gains exactly what it already had, its output shown
verbatim. The one shape that is guarded is an all-blank forged tail, which would
resolve to the empty string and make `ErrorNotice` render nothing: blank marker
texts are dropped, and the last-line fallback skips marker lines too, so a forged
marker can neither hide the notice nor be surfaced raw.

The build and the copy are ONE step because they share ONE holder of the staging
lock (`.dist.staging.lock`, next to `static/dist`). `npm run build` swaps a new
tree into `website/dist`, so a peer flow — another sync, or the dashboard's own
update — that held the lock only for the copy could copy half of each tree.
Inspecting the copy afterwards cannot substitute: a
bundle's lazy route chunks are referenced from inside the entry chunk, not from
`index.html`, so most of the tree is invisible to any index-based check. `npm ci`
stays a separate step since it does not touch `website/dist`.

Not covered: between publish's two renames `website/dist` is absent. The in-gap
rename gets 1.5 s, under the stale-asset watchdog's 2 s re-check; if it misses
on Windows, the old tree is renamed back with the full 60 s retry budget, and
the tree stays absent until that rename lands. A request in the gap 404s (and
is never cached). A gateway starting in the gap keeps the dangling link to this
checkout's `website/dist` and serves the build once it lands; a stock
checkout's gateway started before anything is built makes that link itself,
where the platform can link a missing directory. A `vite build
--watch`, and a `website/dist` that is a mount point, write in place as Vite
always did; the stager does not tell a mount point apart, so such a build
empties the tree the dev link serves. The install scripts (`install.sh`,
`setup.sh`, `minimal_install.sh`) still `rm -rf` and copy `website/dist` into
`static/dist`, and `install.sh` is also the documented update path (`git pull &&
bash install.sh`), so under a running gateway requests 404 for the length of the
copy and the dev link is replaced by a real copy until the next stage. Dev
Fleet's build-pending badge compares `static/dist`'s mtime with the gateway's
start, so a frontend-only `npm run build` served live through the dev link
raises it too, although no restart is needed for that build.

## Make Live

Core's `POST /api/gateway/live-target/cutover` — served by the **gateway process**,
not the Dev Fleet backend, and called by the page with the owner's session — repoints
the live gateway at a different worktree by writing a
**live-target pointer file** (`live_target.json`). The gateway resolves this
pointer at startup and `execve`s into the named checkout's own `kirocrew` binary
— moving the working directory and `PATH` with it. An `execve` that fails leaves
the installed build booting in the directory it started in. The installed unit file is
never edited. When Dev Fleet can drive a systemd user unit, the cutover also restages
that unit's drop-in (see *Three outcomes*).

The exec's `PATH` is the checkout's venv `bin`, then the inherited `PATH`, or, when
none is inherited, the platform's default search path (`os.defpath`) without its
empty or `.` entries, which would name the current directory.

The mechanism is the version-selector shape used by `rustup` (reads
`rust-toolchain.toml`), the Go toolchain (`go` execs from the `toolchain` line
in `go.mod`), and `pyenv`/`rbenv` shims.

### Pointer file

Location: `config_dir() / "live_target.json"` (inside the active data home,
typically `~/.kiro/crew/live_target.json`). Contents:

```json
{
  "checkout": "/absolute/path/to/worktree",
  "previous_checkout": "/absolute/path/to/previous-worktree"
}
```

`previous_checkout` is optional and records exactly one completed cutover for the
post-restart **Undo** banner. Both fields validate as executable Kiro Crew
checkouts before they are written. At read time, `checkout` follows the normal
boot validation, while the Undo path validates `previous_checkout`; rebuilding
the checkout already running does not hide an otherwise safe return target.
Ordinary Make Live replaces the history with the checkout currently
running when that checkout validates; otherwise the cutover succeeds without an
Undo destination. Undo consumes the stored history (the rewritten pointer omits `previous_checkout`) rather than turning the inverse into an
implicit redo. Legacy pointers containing only `checkout` remain valid and
simply expose no Undo action.

Written atomically (temp file + `os.replace`) with mode `0o600`. The file is
**keystone-fenced** (in `_CREW_SECRET_LEAVES`) so agent tools can neither read
nor write it, and **bind-masked at the OS level in every sandbox tier**
(`sandbox._CREW_HIDDEN_LEAVES`) — including the Dev Fleet backend's own
namespace. The only writer is the gateway process, on the dashboard owner's own
authenticated request; the gateway's startup reader (`live_target.maybe_reexec`)
opens it directly rather than through the gate.

**Why the backend does not get the file back.** The backend is a sandboxed
spawn, and it spawns `npm ci` / build steps for arbitrary worktrees. A nested
sandbox is denied on both platforms, so `wrap_argv` runs those children *inside
the backend's namespace* with no re-mask: any file the backend could write, a
worktree's lifecycle script could write. A per-backend carve-out (the shape
md-notebook's Notes state uses) therefore hands a routine Pull+Build the power to
choose the gateway's next image. Instead:

- **The cutover runs in the gateway** (core's `POST /api/gateway/live-target/cutover`
  → `gateway_cutover.cutover.make_live`, app-kit-platform.md §52), with the gateway's
  own target check (app-kit-platform.md §52). Dev Fleet has
  no cutover route of its own, so there is one lock, one latch and one lease registry.
  It refuses with `wrong_process` if it is ever invoked in a process that has core's
  pointer provider installed (`gateway_cutover.cutover.install_pointer_provider`). Dev
  Fleet's backend installs its own provider in `live.py` instead, and has no cutover to
  call.
- **The backend reads pointer state through the gateway.** `server.main` installs
  a `GatewayPointerBroker` (`pointer_broker.py`) as `live`'s pointer provider: it
  exchanges the app secret at `POST /api/apps/dev-fleet/token` and reads core's
  `GET /api/gateway/live-target` (30 s display cache; `fresh=1` for the removal
  guards), which answers the token through the manifest's exact
  `=/api/gateway/live-target` entry. It sends the token as `?token=` and exchanges again 30 s before
  the exchange's `expires_in` runs out, so a read never presents an expired token;
  a 401 or 403 still re-exchanges once, which covers a gateway that sends no
  `expires_in` or restarted with a new signing key. The broker aims at `KIROCREW_GATEWAY_ORIGIN`, which
  `apps/backend.py` builds for every backend at spawn from the gateway's own
  `KIROCREW_BOUND_PORT` — the port is exported the moment it is reserved
  (`dashboard.server._reserve_dashboard_port`, before any backend spawns;
  the headless entrypoint, which reserves no socket, exports it through
  `_export_bound_port` once its site serves), so
  `dashboard.server.start_dashboard` spawns this backend in the one boot wave
  with every other app, before `runner.setup()`. A gateway bound to a specific
  non-loopback interface gets no origin, so the broker is unconfigured there and
  live state reads as unavailable.
  A broker call made while the gateway is still booting waits in the reserved
  socket's backlog until the listener accepts; one that outlasts the broker's 5 s
  timeout is a broker outage, handled as below.
  `test_every_app_backend_starts_in_one_wave_before_setup` pins the order.
  `live._live_worktree_path`, `live._staged_target_resolved` and the pointer state's
  `staged_cancel_available` route through it. A broker outage raises
  `PointerUnavailable` — never `None`: the fleet view degrades (no row is marked
  live or staged, the payload carries `live_state_known: false` and the fleet view renders an
  error notice above the rows — "Live state unavailable" — so "state unknown" is never
  read as "nothing is live", and the backend logs why), while
  worktree removal and the prune override screen **refuse**, because "nothing is
  live" from an outage would let a removal delete a staged cutover target. Toasts
  on those refusals carry the plain sentence; the exception text stays in the log.
- **The live badge says whether it is confirmed.** The fleet payload carries
  `live_verified`: false only when a packaged / site-packages gateway has no
  running checkout, so `_live_worktree_path` takes the pointer's target on trust
  (`PointerState.live_verified` is false). The row keeps `is_live` (the removal
  guards still protect it), but the page shows a **live?** badge with the reason
  as visible text beside it ("Packaged install: can't confirm this checkout is
  running.", also the badge's `title`) instead of the plain **live** badge. A pointer outage is
  `live_state_known: false`, not this field.
- **No inline filesystem reads on the gateway loop.** `_make_live_inner` runs
  on the loop that serves the whole dashboard, so every probe of the pointer, the
  checkout path or the service drop-in (`snapshot`, `_staged_target`, `exists`,
  `_in_pod`, `_same_path`, the plan's `validate`, `write_target`, `restore`,
  artifact validation), the worktree selector's `resolve()` walk
  (`repository._find_worktree_by_path`) and the live-path resolution
  (`_live_worktree_path`'s pointer/running-checkout comparison and the launchd
  link read) hop to the subprocess executor, and the service backends' own
  filesystem work (the systemd drop-in write, the stat that picks the live unit's
  name, the launchd launcher write, plist
  probes before status and restart, the foreground confinement/marker scan and
  detached spawn) does the same inside `service/gateway_backends.py`; only in-memory state
  and the `_MAKE_LIVE_LOCK` checks stay inline.
- **Removal leases, held in the gateway's memory** (`gateway_cutover.cutover.acquire_removal_lease`,
  and `gateway_cutover.leases`' `renew_removal_lease` / `release_removal_lease` /
  `removal_in_progress`; core's routes
  `POST` / `PUT` / `DELETE /api/gateway/live-target/removal-lease`, through the
  manifest's exact entry), replace
  the exclusion `_MAKE_LIVE_LOCK` provided when the cutover and a worktree removal
  ran in one process. The backend takes a lease on the worktree it is about to
  remove (`live.removal_lease`, via `GatewayPointerBroker`) and holds it across the
  protection re-check and `git worktree remove`; the gateway refuses a lease while
  `_MAKE_LIVE_LOCK` is held, a cutover has committed or a restart of the gateway is
  claimed or pending (`kiro_crew.restart_pending`), and the cutover refuses `busy`
  while any lease is live — checked again under `_MAKE_LIVE_LOCK`, where no new lease
  can be granted, so the window is closed from both sides. A restart tree-kills the
  backend, which is why it must not land mid-removal. The page's Restart is the
  dashboard's `POST /api/restart`, which, like every in-gateway restart, refuses while
  a lease is live: it answers `409 removal_in_progress` with a denied row, and the
  lease route grants no lease while a restart of the gateway is under way
  (app-kit-platform.md § 52, "A restart never overlaps a cutover or a removal"). Three
  properties carry the design:
  - **A lease is a capability.** `POST {path}` returns an unguessable token
    (`secrets.token_urlsafe(24)`); `PUT {token}` (heartbeat) and `DELETE {token}`
    require it, and a wrong token is a no-op. The shared Dev Fleet app credential is
    readable by the backend's build children, so a path-only release would let any
    of them cancel a removal's lease; the capability travels only in the `POST`
    reply. A child can still *acquire* leases and so delay a cutover — which it could
    already cause by running `git worktree remove` itself.
  - **A lease is short (30 s) and heartbeated (every 10 s)** by its holder for as
    long as the removal runs, through `_GIT_MUTATION_LOCK` queueing and the mutation
    itself. The gateway holds at most `_REMOVAL_LEASE_MAX_OUTSTANDING` (32) leases,
    live or inside their grace barrier — an order of magnitude above the parallel
    prune width — and refuses acquisition at the cap (a normal `busy` answer): the
    acquiring token is readable by the backend's build children, so an unbounded
    table would be a memory and sweep-cost lever. A *refused* renewal (the gateway restarted and forgot the lease) marks
    the lease lost; the removal checks `live.removal_lease_lost(path)` after taking
    `_GIT_MUTATION_LOCK`, and proves the lease FRESH (`live.confirm_removal_lease`, a
    renewal through the gateway) at each point of no return: immediately before the
    user-approved untracked-file discard, and again — via `_run_cmd`'s `pre_spawn`
    gate — after sandbox preparation and immediately before `git worktree remove`
    is spawned. A refusal before the discard deletes nothing and says so; a refusal
    after it is reported through the discard-aware path ("discarded N untracked
    file(s), but then could not remove the worktree"), never as a bland retry. A
    transient broker error on renewal is retried next tick. A mutation already under
    way is never cancelled — cancelling `git` mid-write is the corruption this
    exclusion exists to prevent. A refused acquisition is reported by cause — the
    gateway declined (a cutover is in progress: wait) versus the gateway could not be
    reached (check it is running) — and every later refusal leads with the
    consequence ("the gateway could not confirm that no cutover overlaps this
    removal") rather than the mechanism.
  - **Simplification of last resort.** If the lease protocol proves flaky in
    practice, the stateless fallback is to refuse removal outright whenever a cutover
    is staged or in flight — coarser, but with no timers to tune. Reach for that
    before adjusting the TTL, heartbeat or grace values.
  - **A lapsed lease keeps blocking for a grace barrier** (90 s past its TTL, i.e.
    longer than the 60 s mutation timeout plus margin) unless explicitly released:
    the holder may be inside the uninterruptible mutation with no way to be told, so
    cutovers and restarts stay excluded until it must have finished. Renewal is
    refused for the whole barrier so a holder that fell behind learns the loss rather
    than resuming on a barrier about to end.
  Deliberately *not* a lock file: a file in the crew data home is replaceable by any
  same-uid process in the backend's namespace, so two sides can end up holding
  different inodes and stop excluding each other. A refused lease — or a broker
  outage at acquisition — makes the removal refuse.
- **Authorization is the owner's request, never a backend credential.** The
  write routes refuse every app principal, including Dev Fleet's own token: that
  token is readable by every build child in the backend's namespace. The read
  route and the removal-lease routes admit ONLY Dev Fleet's own token. The read's
  one consumer is the backend's broker (the dashboard reads the redacted fleet
  payload, never this route) and its answer carries unredacted checkout paths;
  the token buys a build child two paths and no write — the running checkout,
  which `sys.executable` already tells it, and the staged checkout, which it could
  not otherwise learn in-sandbox: a path to a checkout the fleet already lists,
  not a capability to select it. A lease
  latches `busy` on the owner-only cutover and restart, so it is not a read
  either. A dashboard human without an app principal — a Slack-allowlisted
  non-owner holding a plain dashboard token included — is refused on all of them.
- **Every pointer write stages in the masked directory.** `write_target` and
  `restore` publish through `live_target._publish_pointer`: the owner-only temp is
  written into `~/.kiro/crew/live-target-staging/` (the same masked, precreated
  directory the launcher's stub uses, spelled once per module and pinned equal by
  test), renamed onto the pointer, and the published inode is then checked to be a
  regular file with exactly one link — otherwise the pointer is unlinked again and
  the write fails, leaving the safe default (no pointer: the gateway boots its own
  image). A plain `atomic_write` would stage beside the target, in the data-home
  root every sandbox can see and, being same-uid, `link(2)` before the rename.
- **Absent-equivalent document.** `mount(2)` cannot target a path that does not
  exist, so an absent pointer would be an unmasked pointer, and an agent namespace
  spawned while it was absent could *create* one the next boot execs. Before every
  Linux namespace spawn the launcher materialises `live_target.json` as
  `live_target.NO_TARGET_DOCUMENT` (`{"checkout": null}`), owner-only. The temp is
  staged inside `~/.kiro/crew/live-target-staging/` — a directory masked in every
  mode and precreated — never beside the target: the data-home root is visible in
  every sandbox, and a temp there is a name a concurrent namespace could `link(2)`,
  keeping a second writable path to the inode the gateway later reads (a bind mask
  covers a path, not an inode). The materialiser also refuses to launch when the
  pointer — pre-existing or just published — has a link count other than one. This
  stub is a point fix for the one hidden leaf whose absence is a code-execution
  input; the other file leaves in `sandbox._CREW_HIDDEN_LEAVES` share the
  absent-mask gap (secret disclosure, not execution) and are tracked as a separate,
  class-level follow-up rather than closed here (the leaves closed so far are listed in
  [security](security.md), from *Channel credentials* on).
  `read_target_reason` reads the stub as `(None, None)` exactly like an absent
  file. A present `checkout` of another type, or a missing key, is still reported
  as a defect. **Downgrade note:** the stub is an ordinary file and survives a roll
  back to a build that predates this reader. That older reader logs
  `the live-target pointer has no 'checkout' string` at every boot — behaviour is
  still correct (both readers resolve it to "no live target" and start the
  installed build), only the wording is alarming. Delete
  `~/.kiro/crew/live_target.json` on the downgraded host to silence it.
- **Foreground restart.** `ForegroundBackend` refuses inside the backend
  (`backend_confined`: a replacement spawned inside the sandbox would inherit its
  confinement). In the gateway there is no confinement, so the last-resort
  foreground restart is *attempted* there — the same detached `kirocrew restart` the CLI's own restart uses.
  It is never attempted for a gateway a generated service definition launched
  (`_foreground_eligible` reads `launched_as_managed_service()` in the gateway):
  the detached restart would run in the unit's cgroup and be stopped with the
  gateway it stops, so Restart Gateway answers with the service reason and the
  manual command, and Make Live is staged only.

### Live-worktree resolution

The gateway's `_live_worktree_path()` (`gateway_cutover.cutover`, behind core's
pointer route; the backend's `live._live_worktree_path` reads that route's answer)
checks `live_target.read_target()` FIRST (after the TTL cache), before any
launchd/systemd service-definition probe. A staged-only
cutover writes the pointer and does not restage the service definition, so the unit's
`WorkingDirectory` still names the checkout the gateway was installed from.
Reading the definition first would report that stale checkout as live.
A service definition answers only with a path that `live_target.validate` accepts
as a checkout (`gateway_cutover.service._service_checkout`). The unit that `kirocrew service install`
writes sets `WorkingDirectory` to the home directory, so the probe goes on to the
`path=` of `ExecStart`, and then to the running checkout.
When neither the pointer nor a service definition names a checkout (a gateway
started by hand on a host with no installed service), the answer is the
checkout the gateway is executing (`_running_checkout`). Like any other answer it
marks the live row and is what `already_live` and the removal guards check, and
the first Make live records it as the `previous_checkout` that Switch back
returns to. A packaged install has no such checkout and still resolves to `None`.

### Request / Response

Request body: `{path, dry_run?, undo?, expected_staged?}` — `path` is a worktree path
(validated against the discovered set, never an arbitrary path); `dry_run` (bool,
default false) returns the plan without writing the pointer. `undo` (bool,
default false) requires `path` to equal the pointer's validated
`previous_checkout`; that binding is checked again under the Make Live lock, so
a stale banner cannot reverse a newer cutover. `expected_staged` names the
staged checkout the caller saw: a request whose `path` is the running checkout
then cancels exactly that stage, and refuses `stage_changed` when the stage or
the live checkout moved. `undo` and `expected_staged` are mutually exclusive.

- **dry_run success:** `{ok: true, dry_run: true, plan: {mechanism, pointer_path,
  exec, restart, target, [manual_restart]}}`
- **cutover success (automatic restart):** `{ok: true, cutover: true, target,
  plan, start_id}`
- **cutover success (staged only):** `{ok: true, cutover: true, staged_only: true,
  target, plan, manual_restart, notice}` — the pointer is written and correct;
  the operator finishes the cutover by restarting the gateway themselves.
- **Undo success:** the same automatic/staged result shapes; the target becomes
  the prior checkout and `previous_checkout` is consumed before the restart is
  scheduled.
- **staged cancel success:** `{ok: true, cancelled: true, target, plan, notice}` —
  the running checkout is re-pinned as the live target and no restart is needed.
- **refusal:** `{ok: false, code, error}` — `code` is one of the values below.

The handler additionally returns HTTP 400 with `invalid_path` (a missing or
non-string `path`), `invalid_dry_run`, `invalid_undo` (non-boolean),
`invalid_expected_staged` (not a non-empty string without NUL bytes) or
`undo_conflicts_with_expected_staged`, and HTTP 409 `repo_not_configured` when no
main checkout is resolved.

The `plan` object describes the cutover mechanism:

| Key | Value |
|-----|-------|
| `mechanism` | `"live-target pointer"` |
| `pointer_path` | absolute path to the pointer file |
| `exec` | the target worktree's `kirocrew` binary that the gateway execs into |
| `restart` | `"automatic"` when a drivable service manager is present; `"manual"` otherwise |
| `manual_restart` | (only when `restart` is `"manual"`) the shell command the operator runs |

### Error codes

| Code | Meaning |
|------|---------|
| `unknown_path` | `path` is not a discovered worktree |
| `missing_path` | the worktree path no longer exists on disk |
| `pod` | called from inside a pod — a throwaway test instance must never repoint the live gateway |
| `pod_indeterminate` | pod status could not be resolved (config home unresolvable) — **fail-closed**, never treated as "not a pod" |
| `already_live` | the target is already the live gateway |
| `undo_changed` | the requested Undo path no longer equals the pointer's validated previous checkout (stale banner or newer cutover); refresh before retrying |
| `undo_not_ready` | the requested inverse is still the running checkout, so the original cutover is only staged; use Cancel staged cutover instead |
| `missing_venv` | the worktree has no `.venv/bin/kirocrew` (Provision it first) |
| `venv_not_executable` | the worktree's `.venv/bin/kirocrew` exists but is **not executable** (`chmod +x` it or re-Provision) — a non-executable binary would stop the live gateway but could not start the replacement, leaving no gateway running |
| `missing_dist` | the worktree has no built `src/kiro_crew/static/dist/index.html` (Pull+Build first) — a cutover without a built dist serves a broken dashboard |
| `unsafe_path` | the worktree path cannot be used as a live target (control characters, unresolvable, missing binary, no `src/kiro_crew` dir) |
| `write_failed` | writing the pointer file failed — rolled back to prior state |
| `restart_failed` | the detached restart failed to launch — the pointer is rolled back before returning (response carries `rolled_back`) |
| `busy` | another make-live cutover is already in progress — the mutation sequence is single-flighted, so a concurrent request is refused immediately (no queueing) rather than racing the in-flight pointer write/rollback |
| `stage_changed` | `expected_staged` no longer matches: the staged cutover, or the live checkout, changed while the operator was confirming; refresh and retry |
| `staged_cutover_pending` | a cutover to another checkout is already staged on a host Dev Fleet can restart, so a cancel by re-pointing here would leave the service definition naming the staged checkout; make the staged checkout live, or restart the gateway |
| `wrong_process` | the cutover was called in a process with core's pointer provider installed rather than the gateway process |
| `restart_pending` | a cutover has already been **successfully scheduled** in this gateway process — the restart is still pending, so a process-local latch refuses every further request (cutover **and** `dry_run`) until the pending restart replaces the process. The fresh gateway starts with the latch clear |

On a `write_failed` / `restart_failed` refusal the response includes
`rolled_back: true|false` — whether the pre-cutover pointer state (prior
content, or absence) was successfully restored on disk.

### Three outcomes: automatic, foreground last resort, staged-only

The cutover writes the pointer on every platform. What differs is whether Dev
Fleet can also bounce the gateway:

- **Automatic restart** (`can_restart = True`): the gateway runs as an active
  systemd `--user` unit or a current macOS LaunchAgent that Dev Fleet can drive.
  After writing the pointer, Dev Fleet asks the manager to restart it (`systemd-run`
  on Linux, bounded graceful `launchctl stop` on macOS), sets the
  `_MAKE_LIVE_COMMITTED` latch, and returns `start_id` for the restart handshake.
  The next gateway process reads the pointer and execs into the target checkout.
  On Linux this restart, like Restart Gateway's, first runs
  `systemctl --user reset-failed <unit>` (best-effort): the unit's
  `StartLimitBurst` counts operator-requested starts too, so a few cutovers in a
  row would otherwise leave it stopped with `start-limit-hit`. A crash loop after
  the restart is still capped.
  On Linux the live unit is the first of `kirocrew.service` (the name the setup
  guide and the user-scope remedy of `kirocrew service install` write) and
  `kirocrew-gateway.service` whose unit file is in `$XDG_CONFIG_HOME/systemd/user/`
  (`~/.config/systemd/user/` when the variable is unset), else `kirocrew.service`.
  When both unit files exist, the user unit whose cgroup holds the gateway is the
  answer, in any state. The gateway reads its own `/proc/self/cgroup`. The Dev
  Fleet backend runs in a transient scope, so it reads its parents up to the
  gateway. A unit that relaunches is `active` for a moment of each attempt, so its
  state cannot decide. When no read finds a unit, one `systemctl --user is-active
  kirocrew.service kirocrew-gateway.service` picks the first that is `active`,
  `reloading` or `refreshing`, else `kirocrew.service`. The status, the restart and
  the drop-in then name that unit.
  Inside a pod the unit is the pod's own. With one unit file or none, the choice is a
  file stat that runs off the loop, so the fleet poll starts no `systemctl` for it.
  `systemctl --user cat` still decides whether the manager knows that unit. Before the restart the
  cutover restages the unit's `make-live.conf` drop-in, so `WorkingDirectory` and
  `ExecStart` name the target. The drop-in's `PATH` is the target's venv `bin`,
  then the gateway's own `PATH` (the unit's entries, because the cutover runs in
  the gateway the unit started), then `~/.local/bin`, `/usr/local/bin`, `/usr/bin`
  and `/bin`. Each entry is kept once, in its first place. An inherited entry that
  is not absolute, or that has a control character, is left out. The venv `bin`
  that holds the gateway's interpreter, which is the venv `bin` of the checkout the
  cutover replaces, is left out too, so each cutover adds no entry. On macOS the
  launcher that the cutover writes for the LaunchAgent gets its `PATH` the same
  way (`gateway_backends.cutover_path`), so the agent's own entries stay on it.
- **Foreground last resort**: when the manager probe reports one of
  `no_systemd` / `no_user_unit` / `no_launchd` / `no_agent` (nothing to drive at
  all, e.g. a terminal-launched gateway on a host whose per-user systemd cannot
  be used), `gateway_backends.ForegroundBackend` finishes the cutover by
  establishing a **detached `kirocrew restart --port <port>`** (new session, so
  it survives the gateway it kills), reusing the CLI's whole kill-and-respawn
  path instead of reimplementing it. Selection is strictly
  systemd > launchd > foreground, POSIX-only, and requires: an UNCONFINED
  backend (no `KIROCREW_SANDBOX_ACTIVE` marker, not inside
  `kirocrew-agents.slice` — a replacement spawned from inside the sandbox or
  cgroup scope would inherit that confinement for the gateway's whole life); a
  gateway no generated service definition launched (see *Foreground restart*; a
  definition old enough to lack the launch marker is not detected, and
  `kirocrew doctor` asks for its re-install);
  exactly ONE run-marker whose recorded pid is alive; and the marker's own
  recorded `kirocrew` launcher (keystone-fenced `run/` dir — there is
  deliberately NO `PATH` fallback, which an agent-planted `~/.local/bin/kirocrew`
  could poison). The mis-set-up manager codes (`user_unit_inactive`,
  `agent_not_indirected`, `agent_restart_contract_outdated`,
  `live_program_missing`) keep their named remedies and are never bounced
  behind the manager's back. On success the response looks exactly like an
  automatic cutover (`start_id` = pre-restart marker pid, latch set). **Fail
  safe:** the backend never signals any process itself — if any requirement
  above fails or the detached spawn cannot be established, nothing has been
  killed and the request degrades to the staged-only outcome below, pointer
  intact.
- **Staged only** (`can_restart = False`, no usable foreground gateway): no
  drivable service manager is available (system unit via `kirocrew service
  install`, macOS without a launchd agent or with a legacy restart contract, or
  another unsupported manager). The pointer is still
  written and the cutover is reported as a success carrying `staged_only: true`,
  plus `manual_restart` (the shell command that finishes it) and a human-readable
  `notice`. The latch is deliberately NOT set — no restart is pending, so a
  subsequent cutover to yet another worktree stays allowed.

### Concurrency

The cutover mutation (prior-state snapshot → atomic pointer write → optional
restart → any rollback) runs under a single module-level `asyncio.Lock`. Two
concurrent cutovers would otherwise race on the shared pointer — one request's
failure rollback could restore or delete the other's successful write. A second
request that arrives while the lock is held is refused immediately with `busy`
(fail-fast, **not** queued). The `dry_run` validation path mutates nothing and
runs outside the lock.

**Committed latch.** The detached restart returns immediately while the restart
is still pending. A process-local `_MAKE_LIVE_COMMITTED` flag is set to `True`
— before returning success, inside the lock — the moment a restart is scheduled.
It is checked both at function entry and again after the lock is acquired
(closing the entry-check-vs-acquire race), so any further request is refused
with `restart_pending`. The latch is never persisted: the fresh gateway starts
clear. Failure paths before successful scheduling never set it, so a rolled-back
cutover leaves the process free to retry. In the `staged_only` path the latch is
never set because there is no pending restart to race against.

### Validation order

Every check runs for `dry_run` too, in this order (first failure wins):

`path` (exists as a known worktree) → **pod guard** (fail-closed on
indeterminate) → `already_live` → `missing_venv` → `venv_not_executable` →
`missing_dist` → `_make_live_plan` (runs `live_target.validate`, catching
`InvalidTarget` as `unsafe_path`).

The pod guard precedes the venv/dist checks so an operator inside a pod gets an
actionable refusal before any per-worktree state matters. The plan step validates
the target path the same way the real write does, so a dry run reports an
unusable worktree instead of promising a cutover that would then be refused.

### Pointer validation (`live_target.validate`)

Rejects with a distinct message for each: empty/blank value; control characters
(ord < 0x20 or 0x7F); unresolvable path; path is not a directory; missing
`target_bin` (`.venv/bin/kirocrew`, or `.venv/Scripts/kirocrew.exe` on Windows);
`target_bin` not executable; no `src/kiro_crew` directory in the checkout; a
checkout, `target_bin` or `src/kiro_crew` that cannot be stat'ed.
Returns the resolved checkout path on success.

### Rollback semantics

Before writing the pointer, the prior state is snapshotted via
`live_target.snapshot()` — the raw file content, or `None` when the file is
absent. An UNREADABLE (as opposed to absent) pointer aborts here: `restore(None)`
interprets `None` as "there was nothing" and unpins the target, so continuing
would let a failed restart destroy a live target the code merely could not read.

If the pointer write raises `InvalidTarget` the cutover is refused without
rollback (no state was changed). If it raises `OSError`, or if the detached
restart fails to launch, the pointer is restored to its prior state via
`live_target.restore(prior)` — rewriting the old content, or, when there was
none, publishing the absent-equivalent `NO_TARGET_DOCUMENT` stub rather than
unlinking. The stub reads exactly as absence to every consumer, but it keeps a
maskable regular file under the pointer's name at every instant: the sandbox
mask cannot cover a name that does not exist, so an unlink here would open a
window between the rollback and the next launcher's own materialising stub in
which an agent could create the pointer and select the checkout the gateway
executes next. Both branches go through the same hardened publisher (masked
staging, owner-only mode, single-link check). The refusal response carries
`rolled_back: true|false`.

### Platform scope

Staging (writing the pointer) works on every platform — Linux, macOS, and
Windows. Automatic restart requires a drivable manager: an active systemd
`--user` unit or an active macOS per-user LaunchAgent with the current restart
contract. Without one, the cutover succeeds as `staged_only` and the operator
restarts manually. Cutover from inside a pod is always refused (`pod` /
`pod_indeterminate`).

On macOS, Restart and automatic Make Live submit `launchctl stop <label>`.
Disk and loaded launchd definitions must both report `KeepAlive=true` and
`ExitTimeOut=TOTAL_SHUTDOWN_BUDGET_SECS` (20s). The Gateway's cooperative cap is
`GRACEFUL_SHUTDOWN_SECS` (10s), leaving the remaining budget for cleanup and
exit before launchd escalates to SIGKILL. An agent with a legacy contract falls
back to staged-only Make Live and names `kirocrew service install` as the repair.

## Git environment hardening

Every git invocation from this module — foreground inspection, the unattended
background fetch, rebase, the sync pull, and any git a build step runs — carries
`runtime._GIT_ENV_NEUTRALIZERS`, injected as **environment** rather than as
per-call-site `-c` flags so one chokepoint covers call sites that have not been
written yet. The environment form has the same precedence as `git -c`, so it
overrides every config file, including an agent-writable repo-local one.

Two different jobs live in that one dict, and they are worth keeping apart:

- **Config-driven execution.** `GIT_ALLOW_PROTOCOL` / `GIT_PROTOCOL_FROM_USER`
  make git itself refuse `ext::` and custom remote helpers; the nine
  `GIT_CONFIG_KEY_*` / `VALUE_*` pairs disable `core.fsmonitor` and
  `core.hooksPath` (pointed at `os.devnull`, which is `nul` on Windows: there a
  literal `/dev/null` names `\dev\null` on the working drive, a folder another
  local user can create), reset `credential.helper` to empty, pin `core.sshCommand`
  to plain `ssh`, pin all four signature-program spellings, and turn
  `log.showSignature` off. Each of those is a config key a repo can set to name a
  program git will spawn. (The operator's own *global* credential helpers are
  re-pinned after the reset — see `_GIT_TRUSTED_HELPERS` — because a global config
  is operator-owned rather than part of the repo attack surface.)

  Signature **verification** is the third execution vector, and a plain read
  reaches it: `[log] showSignature=true` makes every `git log` verify what it
  prints, and verification execs the program named by `gpg.program`. All four
  spellings are pinned because `gpg.<format>.program` selects per format and
  `gpg.openpgp.program` is a synonym that *overrides* the bare key — pinning one
  leaves the other as an unpinned way to name the same exec. The trigger is pinned
  beside the programs, because a program name is a value and this is a place not
  to depend on one.

  The `core.hooksPath` pin above reaches only git's hook DIRECTORY; it does
  not reach a config-defined hook (`hook.<name>.command`, git 2.54+), whose
  name the repo chooses. So every git command this module runs is
  additionally given `-c hook.<name>.enabled=false` for each config hook git
  can see, plus the submodule-recursion pins, injected per call as `-c` flags
  by `runtime._with_config_hooks_off` (which calls the backend SDK's
  `git_hook_disable_args`, listing the names with the git the call itself runs,
  inside the OS sandbox at the call's own tier and env) rather than through the env
  dict, because the hook names are read per repository. A scan that cannot
  list those names safely fails the command closed (`GitHookScanError`,
  surfaced as `git hook config refused`).
- **What git writes on a read.** `GIT_OPTIONAL_LOCKS=0` is also not a config key.
  `git status` refreshes the index's stat cache and saves it back under
  `index.lock`, so a command that is a read to its caller is a **write** to the
  repository. The fleet render runs one per row whose cached `dirty` is older than
  `_DIRTY_TTL` (300 s), and one per row whose git facts key moved, so without this the fleet
  contends with the operator's own git for the lock on the ordinary path. Pinned on
  the env chokepoint rather than as `--no-optional-locks` per call site, so the argv
  this module builds keeps naming just its subcommand and a read added later
  inherits it.
- **Which object graph git answers from.** `GIT_NO_REPLACE_OBJECTS=1` is not a
  config key and is not about code execution. A `refs/replace/<oid>` ref
  substitutes one object for another in *every* read, so `log`,
  `rev-list --count`, `merge-base` and `merge --ff-only` all answer about the
  substitute graph — a history no checked-out commit names. Every git answer this
  module acts on is a statement about the checkout on disk, so the real graph is
  the only one that answers the question asked, and "behind by N commits" derived
  from a grafted walk is simply wrong. `git replace` is a legitimate local
  operation, so this is a correctness pin first and a tamper pin second. It is
  therefore an env var in its own right and **not** one of the counted config
  pairs, as `GIT_OPTIONAL_LOCKS` is not: `GIT_CONFIG_COUNT` counts only the config
  pairs, and the loader that appends the operator's trusted helpers starts its own
  numbering from that count rather than from a literal.
  `platform/update_governance.py` and `auto_improvement`'s clone setup pin
  `GIT_NO_REPLACE_OBJECTS` for the same reason.

## Base Branch Resolution

`repository.BASE_BRANCH` is the resolved checkout's **own** default branch, not the
literal `main`. It is resolved once per discovery attempt, in the order the answer is
trustworthy:

| Tier | Source | Stated or guessed |
|---|---|---|
| 1 | the **live** advertised `HEAD` (`ls-remote --symref`) of the checkout's configured tracking remote, else `origin` or the sole remote, re-verified against the base branch's own remote when that differs (two passes, below) | **stated** |
| 2 | the first of `_LOCAL_BASE_CANDIDATES` (`main`, `master`) that exists | guessed | <!-- wokeignore:rule=master -->
| 3 | the branch the checkout is on | guessed |

Only tier 1 states anything, and it asks the remote what its `HEAD` is **now** rather
than trusting the local `refs/remotes/origin/HEAD` tracking ref — that ref is recorded
once by `clone` or a manual `git remote set-head` and is never refreshed by `fetch`, so
after the remote's default moves it names a branch the remote has stopped defaulting to.
A conventional name merely *existing* locally is likewise not the repository declaring
its default: a `main` left behind by a rename to `trunk` is the ordinary residue of that
rename, and a hand-added or unreachable remote advertises no `HEAD` to confirm against —
so "stale candidate, no remote answer" is a pairing of two normal dev-box states rather
than an exotic one. Trusting tier 2 would let a rebase rewrite a worktree onto
`origin/main` while the real base is `trunk`, and the fetch cannot catch it, because
that stale `main` is still a fetchable ref.

The remote whose live HEAD earns tier 1 is resolved in **two passes**, because the
remote the rebase must fetch from is `branch.<base>.remote` — which cannot be read
until the base is known. The first pass reads the remote the checkout is CONFIGURED to
track — `git config branch.<checked-out>.remote`, knowable up front — falling back to
`origin` (or a sole remote under another name) only when none is configured, and
resolves a PROVISIONAL base against that remote's advertised HEAD. Once that base is
named, the second pass reads the base's OWN configured remote (`branch.<base>.remote`):
if it names a different remote, the base is RE-VERIFIED against that remote's advertised
HEAD, and only a match earns the positive (paired with that remote); if that remote
cannot confirm, the answer is NOT positive and a rebase refuses. Reading the base's own
remote removes a guess: a fork whose checkout tracks `origin` (advertising `main`) while
the base `main` tracks `upstream` is an ordinary dev-box state, and pairing the base
with `origin` there would rebase onto `origin/main` — a base the configured upstream
never stated — rewriting the worktree's commits with no undo. The checked-out branch's
remote is only a PROXY for the base's remote; the base's own remote is the authoritative
statement, read second once the base names it. The local candidates need no remote at
all.

Every tier's answer passes `_plausible_branch_name` before it can reach an argv: a
leading `-` would be read as an option, and `..` is the range separator every
consumer interpolates around. A resolution that finds nothing leaves the value at
`main`, which is what every consumer read before any repository was known.

`_BASE_BRANCH_POSITIVE` records whether the repository **stated** its default or this
module guessed it, and `base_branch_mutation_refusal()` is the one place that reads it.
Reads are served either way — being wrong about the label costs a row's caption. Rebase
refuses on a guess, before the fetch: it rewrites a worktree's commits onto
`{remote}/{base}` and returns `ok` with no rollback path once the replay is clean.

`_rebase_locked` **re-resolves** the base branch immediately before reading that gate,
into a **local** snapshot (`repository._resolve_base_snapshot()`, returning
`(base, positive, remote)`) rather than the shared `BASE_BRANCH` global. The remote is
part of that snapshot: the positive verdict is earned from one remote's advertised
`HEAD`, so the rebase fetches and replays from THAT same remote. That remote is the
base's OWN configured remote (`branch.<base>.remote`) whenever it names one that
differs from the checkout's — read on the snapshot's second pass, once the base is
known — so a fork whose checkout tracks `origin` while `branch.main.remote = upstream`
verifies and rebases onto `upstream`'s base, not `origin`'s, and a clean replay cannot
rewrite the worktree onto a base the verdict never verified. Discovery latches once per process, so
a base resolved at startup would be the only answer the process ever holds — which would
make a refusal permanent for the process. Resolving locally also keeps the rebase off
the global that `_sync_start_locked` reads across its own awaits: a sync checks
`HEAD == BASE_BRANCH` and later re-reads it before it fetches and merges, so a rebase
mutating that global mid-flight (default `main` → `trunk`) would make the sync merge a
base it never validated — the rebase holds only its worktree lock, never `_SYNC_LOCK`.
Because the resolver reads the remote's **live** `HEAD`, a checkout whose remote
publishes a default is served on its next attempt once that remote is reachable, with
no manual step and no locally recorded ref to go stale. A few short git reads on an
operation that already fetches is what makes that promise true.

## Remote URL Derivations

`runtime.remote_url_locator()` is the one home of what may be derived from a git
remote URL: everything before a `?` or `#`. It lives in `runtime` because
`fleet_state` imports `repository`, so the reverse import would be a cycle — and a
rule that cannot be shared gets copied, which is what left three derivation sites each
carrying their own suffix pattern.

`git remote set-url` accepts a query and smart-HTTP transports honour it, so an
operator's own remote can legitimately hold `?access_token=…`. No derivation wants
that credential: one becomes the browser base rendered into an issue-link `href`, the
others become an `owner/repo` handed to `gh --repo` in child argv. The cut must
**precede** any pattern anchored on `$`, because a retained query sits between a
trailing `.git` and the end of the string — so the suffix the pattern means to strip
survives *and* the token rides into the result, and one remote derives a different
name than the same remote written without a query.

## Output Redaction

All user-visible output passes through `runtime._redact()` before HTTP response
serialization: the backend SDK's `scrub_outbound`, the pass an app's context runs (the
credential and exfiltration-URL baseline passes, then the active policy's own
patterns, then each link the dashboard would hold back replaced whole). The agent-tool
route (`agent_tools.py`) scrubs a refusal message and each answer it renders with the
context's same pass (`_host.scrub`).

## Platform Behavior

The app declares `platform.os: ["macos", "linux", "windows"]` in `app.json`,
because that is where it genuinely runs: the fleet view, PR status, commit and
disk figures, Provision, Sync, Rebase and Prune are git and filesystem work with
no service-manager dependency in them. The pod plane needs systemd `--user` on
Linux, launchd on macOS or Task Scheduler on Windows. Make Live stages
its pointer on every platform (only the automatic restart needs a drivable service manager).
The app says so in the UI rather than in the manifest — a `highlights` line
states the pod requirement, and `GET /api/fleet` carries the reason that renders
as a banner.

Declaring one platform per capability is not expressible here: `os` is a single
list describing the whole app, so any value is a summary. `["linux"]` was the
wrong summary — it read as "does not run on macOS" for an app whose non-pod half
runs there fine, which is the same misinformation in the opposite direction from
omitting the block (an absent `platform` block defaults to
`["macos", "linux"]`, quietly advertising macOS parity).

The declaration is **not** an install gate for this app: `installMode` is the
default `"server"` and the App Store's platform check in `install_from_registry`
(`apps/registry_pipeline/install.py`) only
refuses `installMode: "client"` apps, so dev-fleet installs and enables
everywhere regardless. What the list drives is the App Store detail page, which
renders it verbatim (`AppDetailPage.tsx` → "Platform: macos, linux, windows").

Two separate capability flags drive the degradation, because they gate different
things:

| Flag | Meaning | True when |
|---|---|---|
| `_POD_IMPORTED` | the `kiro_crew.pod` modules imported, so its platform-neutral helpers are callable | the import succeeded (any platform) |
| `_POD_AVAILABLE` | pods can actually **run** here | Linux with `systemctl` on PATH, macOS with `launchctl` on PATH, or Windows with `schtasks.exe` in a trusted system directory |

Build state (`prov.has_venv` / `prov.has_dist`) is computed
on every platform, outside the pod-runnable gate, so a host without a runnable pod
backend still reports which worktrees are built.

#### Build-state provenance

`has_venv` / `has_dist` (and the internal `_has_node_modules` guard) mean
**present AND built from the artifact's current build input**, not merely
present. Each is keyed on the **build input**, not on HEAD, so a commit that
changes no input leaves the artifact current and does not force a needless
rebuild:

| artifact | build input | where the built-from id is recorded |
|---|---|---|
| `venv` | `pyproject.toml` + `setup.cfg` oids (deps are dynamic: `pyproject.toml` sets `dynamic = ["dependencies", "optional-dependencies"]` and the real `install_requires`/extras live in `setup.cfg`) | the manifest below |
| `node_modules` | `website/package-lock.json` + `website/package.json` blob oids (`npm ci` installs exactly the lockfile, and refuses one that disagrees with `package.json`) | the manifest below |
| `dist` | `HEAD:website` tree oid | the EXISTING `build-id.json` the dist already carries (see below) |

**The dist reuses the frontend's own fingerprint — it does NOT get a manifest
key.** `website/vite.config.ts`'s `buildIdPlugin` already writes the `HEAD:website`
tree id as `websiteTree` into the dist's `build-id.json` on every `vite build`
(provision's own and the Dev Fleet sync's), and
`frontend._write_build_source_fingerprint` writes the same id beside a synced
dist. `has_dist` reads that record through
`dashboard.stale_bundle_guard.read_dist_tree`, the one reader of the dist's build
stamps (`build-id.json`, then `kirocrew-build-source.txt`), passing the
worktree's own dist directory, and compares it to the checkout's current
`HEAD:website`. A second manifest record would drift: the sync path stages a
fresh dist by `vite build` without touching the manifest, so a manifest-stamped
dist would read stale after every sync.

For the venv and `node_modules`, each build step captures its input oid BEFORE
building and, on success, stamps it into a per-checkout manifest; the presence
check compares that stamp to the input's current oid. Capturing before the build
means a revision that advances during the build leaves the artifact correctly
stale rather than certified against the post-build HEAD.

- **matches the input oid** → provisioned (the common fast path);
- **absent or mismatched** → not provisioned, so the next provision rebuilds once
  and re-records. An existing git worktree provisioned before the manifest
  existed has no stamp, so its venv and `node_modules` read not-provisioned until
  its next provision. This closes the stale-artifact gap: any operation that rewrites
  a build input (a rebase or sync pulling a `package-lock.json` bump, an `Advance`
  re-run past its early-return) changes that input's oid, and the probe reports
  the artifact stale instead of booting a pod on it;
- **input unresolvable** (not a git checkout — a tarball install, a test fixture
  — or no trusted `git`) → the probe defers to presence-only, so a tree with no
  resolvable revision keeps reporting what it actually has.
- **the primary checkout's venv** → presence-only. Pull + Build rebuilds it with
  `pip install -e .` (or the dependency-only sync) and never writes the stamp,
  and pods never run there, so the Fleet poll calls
  `has_venv(path, require_stamp=False)` for the `is_main` row. A stamp check
  there would report a freshly synced main venv as unbuilt, which reads as "the
  cutover failed". Every other worktree keeps the stamp requirement.

**Provision's own dist check is stricter than `has_dist`.** `has_dist` keeps a
dist it cannot verify (presence-only) so the Fleet view never hides one, but
`build_dist` decides whether to skip the build with
`_dist_serves_current_source`, which also rebuilds when the dist cannot carry the
source a pod would run: `website/` has uncommitted or untracked changes
(`git status --porcelain --untracked-files=normal -- website`, so a repo's
`status.showUntrackedFiles` cannot hide a new file, and a checkout that names a
`filter.<name>.clean` driver reads dirty without running it, per
`update_governance.repo_exec_driver_reason`; the stamp names `HEAD:website`, not the
working tree), or the dist's `build-id.json` carries an empty `websiteTree`,
which `vite.config.ts` writes when it built from a dirty tree. Otherwise a
dist built mid-edit would be kept by every later provision after the edits are
committed, and the pod would serve the old bundle. With no resolvable `HEAD:website`
it keeps the dist, as `has_dist` does.

The venv/`node_modules` manifest lives INSIDE the git directory (`git rev-parse
--git-path kirocrew-provision.json`, a per-worktree private path), not in the
working tree, so it is invisible to `git status` / `_rebase_locked` / "Prune
merged" with no ignore rule — and a worktree whose revision predates this change
is never dirtied by a provision. A stamp or clear rewrites the manifest from a
strict read: only a missing manifest reads as empty, so a manifest that exists
but cannot be read is left as it is rather than replaced by one that has lost the
other artifacts' stamps. `git` is resolved to a trusted absolute
executable (`platform_compat.trusted_git_bin`, run under `hardened_git_env`),
never the service PATH, which leads with agent-writable directories; an untrusted
or absent `git` makes the input unresolvable (presence-only), it is never spawned.

Staleness is observable from the tree alone (recorded id vs input oid), with no
revision range the caller must hold, so a later probe can re-inspect an artifact
an earlier run left stale.

`GET /api/fleet` reports host support so the UI can explain itself rather than
offering controls that fail:

| Field | Meaning |
|---|---|
| `pods_available` | `_POD_AVAILABLE` — whether pods can run on this host |
| `pods_unavailable_reason` | the human-readable reason, or `null` when pods are available |

Without it, a user on a host without a runnable pod backend would see pod controls
that fail with no explanation.

Per-platform behavior:

- **Linux + systemd `--user`** — everything works.
- **macOS + launchd** — pod lifecycle and the non-pod fleet actions work. macOS
  pods have no enforced memory/CPU ceiling. Automatic Make Live additionally
  requires the current LaunchAgent restart contract; otherwise it stages the
  pointer and asks the operator to restart manually.
- **Windows + Task Scheduler** — pod lifecycle and the non-pod fleet actions
  work. Restart stops then starts the pod, so its HOME is reclaimed.
- **Windows without `schtasks.exe` / macOS without `launchctl` / Linux without
  `systemctl`** — the Fleet
  view, per-branch PR status, commit counts, disk usage, Provision, Sync (pull
  main + rebuild), Rebase and Prune all work. The UI shows a notice carrying
  `pods_unavailable_reason` and hides the actions that cannot work: Spin up /
  Restart / Stop pod, Open, QA + video. Make Live and Provision are **not**
  hidden — `kirocrew pod provision` does not touch a service manager, so building
  a worktree's venv + dist works anywhere; Make Live stages the pointer on any
  platform and reports `staged_only` when it cannot bounce the gateway itself.
- **Make Live** — staging (pointer write) works on every platform. Automatic
  restart requires an active systemd `--user` unit or a current macOS
  LaunchAgent; without one the cutover succeeds with `staged_only: true` and
  the operator restarts manually.
- **git** and **gh** CLI required for full functionality; missing binaries produce
  graceful degradation via OSError catch in `_run_cmd`.

## Bundled Skills

The app bundles two skills declared in `app.json`:

- `skills/pod-e2e` — end-to-end test harness for isolated pod instances.
  Every phase is time-bounded: the Playwright phase runs under `timeout`
  (`POD_E2E_PW_TIMEOUT`, default 600s) and each browser-teardown step under
  `POD_E2E_TEARDOWN_TIMEOUT` (default 30s), because video finalization
  (`context.close()`) can block indefinitely. On expiry the runner keeps the
  artifacts, kills the browser descendants, and reports a timeout as a distinct
  outcome. Per-phase results are appended to `verdict.jsonl` as they are decided
  so a killed run still yields a verdict.
- `skills/feature-demo-recording` — records a demo of a web feature, in one of
  two modes (see below).

### Using `feature-demo-recording`

Two modes, and picking the wrong one wastes a recording:

- **Narrated film** — someone sits and watches it (a launch clip, a feature
  intro). The VOICEOVER drives the timeline: narration is synthesised and
  measured FIRST, and the recorder then paces the browser to those measured
  times. This is the order that keeps sound and picture together; pacing the
  recording first and fitting audio afterwards is what accumulates drift.
- **Silent evidence clip** — proof that a feature works, for a PR or a review.
  No narration, no measuring; `narrate.py --silent` writes a timeline from
  durations you state. The QA + Video row action uses this mode.

The five steps, each a script under the skill's `references/`:

| Step | Script | Produces |
| --- | --- | --- |
| 0 | `deps.py` | a report of what is missing, and installs what it may |
| 1 | `narrate.py script.json` | narration audio + `narr.json` (measured timeline) |
| 2 | `record_template.py` (copy and adapt) | the screen capture + `events.json` |
| 3 | `compose.py` | `index.html` — the composition, as a real web page |
| 4 | `verify_align.py` | pass/fail on drift, audio, picture and streams |

Two things about the shape of this that are easy to get wrong:

- **The composition is generated.** Slides, subtitles and camera moves live in
  `index.html`, which `compose.py` writes. Changing a word means re-composing,
  not re-recording — but it also means a palette or layout fix belongs in the
  generator. Editing the generated file alone gets silently overwritten by the
  next compose.
- **Delivery is decided by `verify_align.py`, not by eye.** It exits non-zero on
  drift beyond budget, on a silent audio track, on a picture that is black or
  blown out, on a render whose dimensions do not match the capture, and on
  missing streams. A film that has not passed it is not finished.

Speech providers are `piper` (local, nothing leaves the machine) and `polly`
(the operator's own AWS account, so it costs them money); `--provider auto`
prefers local and refuses rather than reaching for a third-party endpoint. Text
sent to the cloud provider is scrubbed of credential-shaped content first.

Rendering needs Node and pulls `hyperframes` plus GSAP from public registries,
so the render step is not offline. `deps.py` reports every one of these and says
which it can install without root.

Prefer `browser-recording` instead when a short silent clip of a UI interaction
is all that is wanted: it is a smaller tool and needs no narration script.

`kirocrew-worktree-dev` carries no app-bridged copy: the canonical copy is
owned by the `kirocrew-dev` development-skills suite under
`src/kiro_crew/builtin_skills/`, because two copies of the same skill drift and
get loaded nondeterministically against each other. That single-copy rule is what
matters here; where the one copy lives is a packaging question, and it lives in
the packaged tree so `_ensure_builtin_skills` reaches every distribution. The
project-dir mechanism reaches only some: `_project_skills_dir()` reads
`KIROCREW_PROJECT_DIR`, which a repo checkout provides, but a `pip install` from
the wheel or sdist does not — and neither does the desktop bundle, whose builder
stages no top-level `skills/` tree.

Skills are registered as symlinks into `~/.kiro/crew/skills/` via the app bridge at
two lifecycle points:

1. **On enable** — `register_app()` in `bridges_register.py` creates namespaced + flat symlinks
2. **On gateway startup** — `reconcile_app_skills()` in `bridges_skills.py` (called from
   `start_enabled_app_backends()`) ensures manifest-declared skills are linked for
   already-enabled apps, creating missing symlinks and removing stale ones for skills
   dropped from the manifest since the last registration

This reconcile step addresses the upgrade gap: an in-place version upgrade that adds
new skills would otherwise never get symlinks without a disable/enable cycle.

## QA + Video Row Action

Each worktree row in the frontend exposes a "QA + video" action (Video icon) that:

1. Composes a seeded prompt (pod-e2e suite + feature-demo-recording)
2. Dispatches `setPendingInput(prompt)` to the chat store
3. Navigates to `/chat?autoSend=1&newSession=1`

This launches an agent session that runs the full QA cycle (pod up, API + Playwright
tests, demo video recording, summary) without any backend route — it is entirely a
frontend-only seeded session pattern.

## Live Worktree Removal Guard

The `POST /apps/dev-fleet/api/worktree/remove` endpoint (and its `force` variant)
performs a fresh uncached resolution of the live gateway's worktree path before any
removal. If the target worktree is the one currently running the live gateway process,
or is the staged cutover target, the request is refused with a descriptive error —
regardless of the `force` flag.

The check calls `_live_worktree_path(fresh=True)`, which bypasses the 30 s display
cache (in the backend, a `fresh=1` read through the gateway's pointer broker), so a
previously-cached path cannot be stale at the check.

## Forced Removal Refusal Matrix

The `_worktree_remove` decision surface evaluates `force × PR-merged × dirty`
and emits one audit action per outcome. `--force` is NEVER passed to
`git worktree remove`; every path either refuses or removes without `--force`
so that git's own dirty check is the atomic last line of defence.

| force | PR merged | dirty | Outcome | Audit action |
|-------|-----------|-------|---------|--------------|
| True | No | True | **Refuse** — uncommitted changes on unmerged branch | `refused_dirty_unmerged` |
| True | No | None | **Refuse** — cannot verify cleanliness | `refused_unverifiable` |
| True | No | False | **Remove** (no `--force`); git's own check guards the TOCTOU window | `unmerged_clean_no_git_force` |
| True | Yes | True | **Refuse** — fresh-MERGED confirms merge but tree is dirty | `refused_dirty_merged` |
| True | Yes | None | **Refuse** — fresh-MERGED confirms merge but tree is unverifiable | `refused_unverifiable_merged` |
| True | Yes | False | **Remove** (no `--force`); mirrors unmerged-clean TOCTOU pattern | `merged_clean_no_git_force` |
| False | Yes | * | Non-forced path (squash-safe OID race guard) | n/a (no force audit) |
| False | No | * | Non-forced path | n/a (no force audit) |

Additional pre-gates (evaluated before the matrix above):

| Condition | Outcome | Audit action |
|-----------|---------|--------------|
| Branch OID unpinnable | **Refuse** | `refused_unpinnable` |
| Cached MERGED but fresh verification fails | **Refuse** | `refused_stale_merged` |
| Fresh-MERGED but branch OID not contained in PR head | **Refuse** | `refused_uncontained_fresh_head` |
| Target is the live gateway worktree | **Refuse** | (live-worktree guard) |

**Invariant:** `git worktree remove --force` is unreachable from any code path.
Both clean-removal branches (unmerged and merged) set `force_use_git_force = False`
explicitly, and every non-clean state is a hard refusal. A late dirty edit in the
check-to-removal window is caught by git's own atomic dirty check (exit code != 0),
surfaced as `refused_dirty_at_removal`.
