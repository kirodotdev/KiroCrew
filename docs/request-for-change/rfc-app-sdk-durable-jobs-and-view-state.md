---
title: App SDK durable jobs and view state
summary: "`JobSDK` is wired into app contexts and `useAppViewState` ships with AWS Control as a consumer. A frontend `useAppJob` contract is still absent, so the durable-job surface is incomplete. Verified at `80bd0a81f`: `apps/job_sdk.py`, `apps/context.py`, `website/src/app-sdk/viewState.ts`, and `website/src/apps/aws-control/useDrivePageFiles.ts`."
status: partial
revision: v1
author: Kiro Crew
created: 2026-09-06
last-audited: 2026-11-20
audited-at: c157748343
doc-pr:
implementation-prs: [8403]
tracking-issues: []
supersedes: []
superseded-by: []
---
# RFC: App SDK durable jobs and view state

Status: partial. Gateway-side `JobSDK` is wired into `AppContext`, and
`useAppViewState` plus its AWS Control consumer are on main. A frontend
`useAppJob` contract is still absent, so the durable-job surface is incomplete.
The run-lifecycle boundary is also discussed in
[`rfc-durable-run-coordinator.md`](rfc-durable-run-coordinator.md).

## Current SDK boundary

`AppContext` exposes `cron`, `events`, `storage`, and `spawn` when their
permissions allow them, and `job: JobSDK` when the manifest sets
`permissions.jobs` (`src/kiro_crew/apps/context.py`, `AppContext` and
`build_app_context`). So the gateway side has a durable job service. The
frontend has no matching `useAppJob` hook: the barrel exports app API, event,
metadata, navigation, and chat surfaces (`website/src/app-sdk/index.ts`,
`useAppApi`, `useAppEvents`, `useAppInfo`, `useNavigate`, and the barrel
exports). `useAppViewState` ships in `website/src/app-sdk/viewState.ts` but is
not exported from the barrel.

The remaining gap is the frontend: an app that follows a durable job must still
write its own client-side reattachment, because no shared hook supplies it.

`CronSDK` is a separate app-scoped scheduling surface (`src/kiro_crew/apps/cron_sdk.py`,
`CronSDK`). It does not establish a job-run registry for app-initiated HTTP
work.

## Durable work is currently app-specific

### AWS Control backups

AWS Control declares `"jobs": true` in its `app.json`. `_handle_backup_run`
starts the backup as a Job SDK run and returns its run id without waiting for it
to finish (`src/kiro_crew/apps/builtins/aws_control/backend/routes_parts/backups.py`,
`_handle_backup_run`). The in-flight fact therefore lives on the server: a
reload, a navigation away, or a second tab still sees it. The runner still
records completed backup metadata through `_record_run`, and `last_runs` reads
that per-account terminal ledger (`backend/backup_parts/ledger.py`, `_record_run`
and `last_runs`). The status endpoint returns that ledger as `runs` and the
account's job state as `jobs` (`backend/routes_parts/backups.py`, `_handle_backup_status`).

`_STOP` only prevents an upload reached after app teardown
(`backend/backup_parts/uploads.py`, `_STOP` and `_authorize_upload`).

The backup UI's `busy` indicator comes from the server-owned job state, not
only from the mutation (`website/src/apps/aws-control/DrivePageBackup.tsx`,
`BackupSection`: `job?.active != null || runMut.isPending`). The API client
posts directly to the backup route (`website/src/apps/aws-control/api.ts`,
`backupRun`). A fresh mount adopts an in-flight backup through the status
query. That reattachment is AWS Control's own code, not an SDK hook.

### Code Review Sage review runs

Code Review Sage implements its own durable review-run registry. It runs from
its own repository, `KiroCrewCaptain/kirocrew-app-code-review-sage`, at the
commit its adoption pin names (`src/kiro_crew/apps/adoption-pins.json`); the
paths below are in that repository. Its backend
stores lightweight run descriptors in `_RUNS`, writes the registry to
`runs.json`, and reloads it at startup (`_RUNS` in `backend/routes.py`;
`_runs_file`, `_save_runs`, and `_load_runs` in `backend/routes_parts/registry.py`). On load,
`_load_runs` marks a persisted `running` review as `interrupted` because the
in-process driver did not survive the restart. The test
`test_orphaned_running_becomes_interrupted_on_load` enforces that recovery
rule (`tests/test_backend_routes.py`).

That recovery is load-bearing: leaving an orphaned run marked running would
advertise work that no process can complete and could block follow-up actions.
The registry is an app implementation, not an App SDK surface.

### Dev Fleet runs

Dev Fleet runs from its own repository (`KiroCrewCaptain/kirocrew-app-dev-fleet`,
at the commit its row in `src/kiro_crew/apps/adoption-pins.json` names). It tracks
run descriptors in the module-memory `_RUNS` registry and keeps active tasks and
subprocesses in `_ACTIVE_RUNS` (`backend/runtime.py`, `_RUNS` and `_ACTIVE_RUNS`).
Its fleet payload overlays `sync_run_id` and per-worktree provision run IDs at
request time in `_with_live_run_pointers`; `DevFleetPage` uses those pointers
to reattach a mounted page to a current run (`backend/http_api.py`,
`_with_live_run_pointers`; `ui/src/DevFleetPage.tsx`, sync and
provision reattach effects).

The run records and pointers are process memory, so this reattachment applies
within the current gateway process rather than supplying restart durability.
During `dev_fleet_cleanup`, the app closes admission for new runs, snapshots
active work, and kills tracked process trees (`backend/server.py`,
`dev_fleet_cleanup`; `backend/runtime.py`, `_stop_tree`). That cleanup prevents a stopped gateway
from leaving Dev Fleet subprocesses behind; it also shows why a durable record
cannot imply that its original process is still executable.

## Job SDK process scope

`JobSDK` records the liveness of the gateway process. `_ORIGIN` is minted once per
gateway process, a run's worker is a thread in that process, and `reconcile`
resolves every non-terminal record whose origin is not the current `_ORIGIN`
(`src/kiro_crew/apps/job_sdk.py`, `_ORIGIN`, `JobSDK.start`, `JobSDK._execute`, and
`JobSDK.reconcile`). Staleness is decided by one question: whether the gateway
process that minted the record survived.

An app declaring `backend.entryPoint` does not execute its work in that process.
`start_app_backend` spawns the backend under `popen_limited` as a separate OS
process with its own interpreter and rlimit profile
(`src/kiro_crew/apps/backend.py`, `start_app_backend`), and that app's teardown
hook runs on the backend's own aiohttp application rather than the gateway's
(Dev Fleet's `app.json`, `backend.entryPoint`; its `backend/server.py`,
`dev_fleet_cleanup` registered on `on_cleanup`).
`JobSDK.register` binds a kind to a Python callable held in the gateway
(`job_sdk.py`, `JobSDK.register`), so a runner defined in a backend process has no
registration path.

Together the two produce a record that contradicts the work it describes. At
gateway startup `_reap_stale_app_backends` terminates a backend left by a prior
gateway generation only when the pid's identity positively matches the recorded
one; when identity cannot be confirmed the pid is left alone (`backend_runtime/stale_reap.py`,
`_reap_stale_app_backends`). A backend spared by that check keeps executing, and
the new gateway's reconciliation marks its runs `INTERRUPTED`, recording that the
gateway restarted while the run was executing and that no runner is registered for
its kind — a backend-process runner has no registration path, so the resolved
record's `interrupt_cause` is `runner_unregistered` (`job_sdk.py`,
`JobSDK.reconcile`; `job_sdk_records.py`, `CAUSE_RUNNER_UNREGISTERED`).
`INTERRUPTED` is a member of `TERMINAL_STATES`, so that record is neither
reconciled again nor resumed (`job_sdk_records.py`, `TERMINAL_STATES`).

This scope is load-bearing: an app whose run registry is process memory reports
nothing after a restart, and reporting nothing is accurate, while a durable record
written from a process that does not own the work reports a run as ended when it
has not ended. Dev Fleet's registry is the process-memory case (see "Dev Fleet
runs"). `JobSDK` describes work that the gateway process itself executes.

A durable `running` record and a process actually owning the work are therefore
two separate facts, and the public view serves both.
`JobSDK.cancelling_and_live_ids` returns the `cancelling` and `live` run id
sets under a single lock acquisition, so the two fields describe one instant;
`live` is live-table membership — claimed at start, dropped after the terminal
write — the same authority that `cancel` and `reconcile` already consult
(`src/kiro_crew/apps/job_sdk.py`, `JobSDK.cancelling_and_live_ids`).
`_public_view` serves that as the boolean `live` field, computed at read time
from memory — nothing new is persisted, and `origin` and `pid` stay withheld
(`src/kiro_crew/apps/job_routes.py`, `_public_view`). A record whose terminal
write failed twice and a record minted by another gateway process both read
`live: false`, which is what lets an API consumer tell a stale `running`
record from real work between the reconciliation passes that would eventually
resolve it.

## View position is not an App SDK contract

Builtin apps are mounted on the catch-all `/:builtinApp/*` route, and
`BuiltinAppRoute` resolves that parameter to one component
(`website/src/App.tsx`, builtin-app `Route`; `website/src/apps/BuiltinAppRoute.tsx`,
`BuiltinAppRoute`). The host does not provide a builtin-app sub-route contract.

Apps can already read URL search parameters: `CodeReviewSagePage` reads the
`run` query parameter once, with `URLSearchParams` on `window.location.search`,
to select an initial run (`ui/src/CodeReviewSagePage.tsx` in the app's
repository, `CodeReviewSagePage`). The App SDK does not namespace, serialize, or synchronize
view keys for apps, so each app that needs URL-backed state must define that
contract itself.

`useAppViewState` (`website/src/app-sdk/viewState.ts`) persists view state in
host-namespaced storage under `kc:app:<appId>:view`. It is not exported from the
App SDK barrel. AWS Control's drive view uses it, scoped by account
(`website/src/apps/aws-control/useDrivePageFiles.ts`). The selected account is still
local component state (`website/src/apps/aws-control/AwsControlPage.tsx`,
`AwsControlPage`). Neither is encoded in the URL, so they cannot identify an
account or drive in a shareable link. This local-state boundary is load-bearing: a URL can only
restore coordinates that the application has made part of its URL contract.

## Query-client scope

The shared `QueryClient` configures query defaults
(`website/src/api/queryClient.ts`, `queryClient`). It does not make a mutation's
component-owned pending state a server-owned work record. Durable work therefore
requires an app-owned registry or another explicit server contract; persisting
or reusing a client-side pending flag would not establish whether the backend
still has work in progress.
