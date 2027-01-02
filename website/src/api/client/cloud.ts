/**
 * The cloud launcher: preflight, IAM policy, provisioners, durable launch
 * jobs with their sign-in and task reads, and stop/start/destroy of a crew on
 * the operator's own AWS account.
 */

import type { ClientTransport } from './transport'

/* ── Cloud provisioning (GET/POST /api/cloud/*) ──
 * Shapes mirror the backend launch-job model (cloud/launch_job.py). `size_key`
 * is the stable CLI id (light|balanced|power); `balanced` is the recommended
 * "Development" default. */

/** AWS preflight for the cloud launcher. Booleans are per-capability checks;
 *  `note`/`detail` are server-authored human text rendered verbatim. */
/** AWS coordinates a cloud lifecycle call needs beyond the stack tag.
 *
 *  `instanceId` is only meaningful for destroy, where the gateway uses it to
 *  drop the local Instances registration alongside the stack.
 */
export interface CloudCoords {
  profile?: string
  region?: string
  instanceId?: string
}

const cloudQuery = (c?: CloudCoords): string => {
  const q = new URLSearchParams()
  if (c?.profile) q.set('profile', c.profile)
  if (c?.region) q.set('region', c.region)
  if (c?.instanceId) q.set('instance_id', c.instanceId)
  const s = q.toString()
  return s ? `?${s}` : ''
}

export interface CloudPreflight {
  reachable: boolean
  account: string
  arn: string
  ec2_reachable: boolean
  cloudformation_reachable: boolean
  ssm_reachable: boolean
  note: string
  detail: string
  /** Why the credentials check failed, when the gateway could tell: 'cli_missing',
   *  'profile_not_found' or 'region_rejects_credentials'; "" when it could not. */
  cause?: string
  /** For 'profile_not_found': the profile name the AWS CLI said it could not find. */
  profile_missing?: string
  /** The bare program name the AWS CLI could not find while resolving
   *  credentials (usually the profile's `credential_process` command), or "". */
  credential_helper_missing?: string
  /** True when the check failed without a profile and the gateway's own
   *  credentials are environment variables, which are not passed to the CLI. */
  env_credentials?: boolean
  session_manager_plugin: boolean
  /** Copy-pasteable install command for the GATEWAY's platform, resolved
   *  server-side (the browser cannot know that host's OS). "" when the platform
   *  has no one-liner. When the plugin was found but refused, this is the
   *  command that clears the refusal instead, or "" when none is known. */
  session_manager_plugin_command?: string
  /** Where the gateway found a plugin it refused to run, or "". */
  session_manager_plugin_refused_path?: string
  /** The provenance check's reason for that refusal, server-authored, or "". */
  session_manager_plugin_refused_reason?: string
  /** The kind of refusal, so the row can say it in the reader's language:
   *  'other_owner', 'world_writable', 'root_gateway', 'strict_policy', or ""
   *  when no kind covers it (the row then shows the English reason). */
  session_manager_plugin_refused_code?: string
  /** For 'other_owner': the owning account's login name on the gateway's host,
   *  or "" when that uid names no account there. */
  session_manager_plugin_refused_owner?: string
  /** For 'other_owner': the owning account's uid; otherwise null. */
  session_manager_plugin_refused_owner_uid?: number | null
  /** For 'other_owner': every file and folder the check refuses on the way to
   *  the plugin, each with its path and the check's English reason; empty when
   *  the reason above names the only one. */
  session_manager_plugin_refused_components?: { path: string; reason: string }[]
  /** An installed plugin the gateway's aws and ssh children still do not find by
   *  name: where it was found, the folder the gateway leaves off their PATH, and the
   *  check's English reason; each "" otherwise. `session_manager_plugin` stays true. */
  session_manager_plugin_left_off_path?: string
  session_manager_plugin_left_off_folder?: string
  session_manager_plugin_left_off_reason?: string
  /** 'strict_policy' when the strict check is on (its step names that check's rules), else "". */
  session_manager_plugin_left_off_code?: string
  /** The same six fields for an `aws` CLI the gateway found and refused, set
   *  only when credentials did not resolve. No command: none is known to clear it. */
  aws_cli_refused_path?: string
  aws_cli_refused_reason?: string
  aws_cli_refused_code?: string
  aws_cli_refused_owner?: string
  aws_cli_refused_owner_uid?: number | null
  aws_cli_refused_components?: { path: string; reason: string }[]
}

/** One remote-instance provisioner the gateway offers, from
 *  `GET /api/cloud/provisioners`.
 *
 *  `id` is what `POST /api/cloud/launch` names in `provider_id`; `kind` names the
 *  FRONTEND form that collects its inputs (see
 *  `components/remoteProvisionerRenderers.tsx`), so several rows may share one
 *  kind. `label` and `steps[].label` are server-authored and rendered verbatim,
 *  not translated. `posix_only` is informational: the server refuses a launch on
 *  a Windows gateway itself, with 400 `posix_host_required`. */
export interface RemoteProvisioner {
  id: string
  kind: string
  label: string
  posix_only: boolean
  steps: { key: string; label: string }[]
}

export type LaunchJobStatus =
  | 'pending' | 'running' | 'awaiting_signin' | 'done' | 'failed' | 'cancelled'

export type LaunchStepState = 'pending' | 'active' | 'done' | 'failed' | 'skipped'

/** One step of a launch job (preflight/provision/signin/connect). `label` and
 *  `detail` are server-authored and rendered verbatim, not translated. */
export interface LaunchStep {
  key: string
  label: string
  state: LaunchStepState
  detail?: string
}

/** The device-code sign-in prompt surfaced while a job is `awaiting_signin`. */
export interface CloudLaunchSignin {
  url: string
  code: string
  ports?: number[]
}

/** The Kiro identity a managed crew signs in as. Empty fields = Builder ID.
 *  `region` is the IAM Identity Center region, NOT the EC2 region. Never a credential. */
export interface KiroLoginTarget {
  license: '' | 'free' | 'pro'
  start_url: string
  region: string
}

/** `GET /api/cloud/identity` — the launching machine's own kiro-cli sign-in and
 *  the launch target it suggests (Identity Center region left empty: whoami
 *  does not report it, the form asks). A suggestion the user can override.
 *  `discovery: 'unknown'` means whoami could not answer: both fields are null
 *  and the form must not present the Builder ID default as a read value. */
export interface CloudIdentity {
  identity: { account_type?: string; start_url?: string } | null
  suggested_target: KiroLoginTarget | null
  discovery?: 'read' | 'unknown'
}

/** One row of `GET /api/cloud/instance-types`: an EC2 instance type the Region
 *  OFFERS for a Crew host. Offered is not in stock: free capacity is known only
 *  when the launch runs. `zones` are the Availability Zones that offer it. */
export interface CloudInstanceType {
  instance_type: string
  vcpu: number
  memory_gib: number
  arch: 'arm64' | 'x86_64'
  zones: string[]
}

export interface LaunchJob {
  id: string
  /** Which provisioner ran this job. A job persisted before the provisioner seam
   *  existed loads as "aws_ec2", so this is always present. */
  provider_id: string
  /** The identity this launch signs the crew in as; absent on jobs from an
   *  older gateway, which means Builder ID. */
  login_target?: KiroLoginTarget
  profile: string
  region: string
  size_key: string
  /** A custom EC2 instance type launched instead of the `size_key` tier; empty
   *  or absent means the tier. */
  instance_type?: string
  tag: string
  status: LaunchJobStatus
  steps: LaunchStep[]
  instance_id?: string
  signin?: CloudLaunchSignin | null
  signin_detected?: boolean
  /** The owner launched without the Kiro sign-in, or skipped it on the card. A
   *  choice, not a failure: such a crew is not badged "Needs sign-in". */
  signin_skipped?: boolean
  /** The gateway accepted a cancel the launch has not acted on yet. */
  cancel_requested?: boolean
  error?: string
  /** AWS's own text for the failure, whole, when `error` is its plain sentence;
   *  shown folded under it. Absent from an older gateway. */
  error_detail?: string
  /** The AWS action a failed launch lacked that attaching the launcher policy grants.
   *  Empty when AWS named none, the policy does not cover it, or a Deny statement, an
   *  organization's policy or a boundary refused each one; absent from an older gateway. */
  missing_action?: string
  /** True only when a failed provision's rollback found no stack or task for
   *  the launch's tag and its delete confirmed. False or absent (an older
   *  gateway) says nothing either way. */
  never_created?: boolean
  /** A failed provision whose rollback confirmed its delete. */
  rolled_back?: boolean
  /** The last lines the machine printed before it was removed, scrubbed (empty when none). */
  failure_log?: string
  /** A failed launch that left no machine and no crew: closing its card deletes the record. */
  left_nothing?: boolean
  /** The app that launched this host. Its record stays when the card closes: the app reads it. */
  launched_by?: string
  /** When the host was asked to go, and when that was confirmed, epoch seconds; 0 or
   *  absent before. */
  removal_requested_at?: number
  removed_at?: number
  /** Removals of an app's host that failed in a row; 0 or absent while none has. */
  removal_failures?: number
  /** One sentence naming the uploaded source archive a cleanup could not delete. */
  source_left?: string
  created_at: number
  updated_at: number
}

/** One ECS task as `GET /api/cloud/launch/{id}/task` reports it: the Fargate
 *  lane's own answer to whether the crew is still up. `cluster` and `task_id`
 *  are split out of the ARN server-side. `stopped_*` are empty until ECS
 *  reports a stop; `started_at`/`stopped_at` are epoch seconds. */
export interface LaunchTaskSighting {
  task_arn: string
  cluster: string
  task_id: string
  /** ECS's lifecycle word, verbatim (PROVISIONING, PENDING, RUNNING, STOPPED, …). */
  last_status: string
  /** Where ECS is taking the task: RUNNING, or STOPPED once a stop is accepted. */
  desired_status: string
  started_at: number | null
  stopped_at: number | null
  /** ECS's own sentence for why the task stopped; empty while it runs. */
  stopped_reason: string
}

/** The single-task read for one launch. `task` is null when ECS no longer
 *  lists the ARN (ECS drops a stopped task from its list after about an hour).
 *  `read_at` is when THIS read happened, epoch seconds: a status is a reading
 *  at an instant, and the panel shows it as one. */
export interface LaunchTaskReport {
  job_id: string
  task_arn: string
  read_at: number
  task: LaunchTaskSighting | null
}

export function createCloudEndpoints({ get, post, del, j }: ClientTransport) {
  const launcher = {
    // Cloud provisioning (owner-only) — launch a cloud-hosted remote crew on the
    // user's OWN AWS account, then register it as an SSM instance on connect. The
    // launch is a DURABLE gateway job (see cloud/launch_job.py): it survives
    // dashboard navigation and restart, so the UI polls its state rather than
    // holding it in memory. `tag` (kc-xxxx) is the cloud lifecycle handle used by
    // stop/start/destroy; `instance_id` (i-...) is the EC2 id it registers under.
    cloudPreflight: (profile?: string, region?: string) => {
      const p = new URLSearchParams()
      if (profile) p.set('profile', profile)
      if (region) p.set('region', region)
      const s = p.toString()
      return get('/api/cloud/preflight' + (s ? '?' + s : '')).then(j) as Promise<CloudPreflight>
    },
    // `host_policies` is a second launcher policy, present only when the edition
    // attaches host policies to each instance role; `host_policies_notice` says how
    // to apply it, `host_policies_error` why it could not be built. `region` picks
    // the partition: a China or GovCloud Region gets that partition's ARNs.
    cloudIamPolicy: (region = '') => get('/api/cloud/iam-policy' + (region ? '?region=' + encodeURIComponent(region) : '')).then(j) as Promise<{
      policy: string
      host_policies?: string
      host_policies_notice?: string
      host_policies_error?: string
    }>,
    // Which provisioners this gateway offers. Answers on every platform (a Windows
    // host still lists the POSIX-only built-in, and refuses the launch itself), so
    // the setup tab can pick a form before it knows whether a launch would be
    // allowed.
    cloudProvisioners: () =>
      get('/api/cloud/provisioners').then(j) as Promise<{ provisioners: RemoteProvisioner[] }>,
    cloudLaunches: () => get('/api/cloud/launch').then(j) as Promise<{ jobs: LaunchJob[] }>,
    /** The launching machine's own Kiro sign-in — the launch form's inherited default. */
    cloudIdentity: () => get('/api/cloud/identity').then(j) as Promise<CloudIdentity>,
    // `provider_id` is optional on the wire: the server defaults it to "aws_ec2"
    // and answers 400 `unknown_provisioner` for an id it does not offer.
    // The instance types the Region offers for a Crew host (cached briefly by the
    // gateway). 400 for a malformed Region, 502 `aws_call_failed` when AWS could
    // not be read.
    cloudInstanceTypes: (profile: string, region: string) => {
      const p = new URLSearchParams({ region })
      if (profile) p.set('profile', profile)
      return get('/api/cloud/instance-types?' + p.toString()).then(j) as Promise<{ region: string; instance_types: CloudInstanceType[] }>
    },
    // `instance_type` launches that offered type instead of the `size_key` tier;
    // 400 `invalid_instance_type` when the Region does not offer it.
    cloudLaunch: (body: { provider_id?: string; profile: string; region: string; size_key: string; subnet_id?: string; instance_type?: string; login_target?: KiroLoginTarget; skip_signin?: boolean }) =>
      post('/api/cloud/launch', body).then(j) as Promise<LaunchJob>,
    cloudLaunchStatus: (id: string) =>
      get('/api/cloud/launch/' + encodeURIComponent(id)).then(j) as Promise<LaunchJob>,
    // The ECS task a Fargate launch started, read from ECS now (one
    // describe-tasks for the ARN the job recorded). 400 `provisioner_cannot_describe`
    // for a lane with no such read (EC2, whose liveness is the registry), 400
    // `launch_task_not_recorded` when the launch never started a task, 502
    // `aws_call_failed` when the read did not complete. POSIX-only, like every
    // route here that runs the AWS CLI.
    cloudLaunchTask: (id: string) =>
      get('/api/cloud/launch/' + encodeURIComponent(id) + '/task').then(j) as Promise<LaunchTaskReport>,
    // Removes a failed launch that left nothing (409 launch_job_kept for any other).
    cloudLaunchDelete: (id: string) =>
      del('/api/cloud/launch/' + encodeURIComponent(id)).then(j) as Promise<{ deleted: string }>,
    cloudLaunchCancel: (id: string) =>
      post('/api/cloud/launch/' + encodeURIComponent(id) + '/cancel').then(j) as Promise<LaunchJob>,
    // Fetches the device-code prompt while the job is awaiting sign-in; 409 when
    // there is no pending prompt (surfaced as ApiError(409) to the caller).
    cloudLaunchSignin: (id: string) =>
      post('/api/cloud/launch/' + encodeURIComponent(id) + '/signin').then(j) as Promise<{ signin: CloudLaunchSignin }>,
    // Starts the Kiro sign-in AGAIN on a crew whose launch finished unsigned: a
    // fresh device code, run with the `login_target` the job was created with, so
    // a company-SSO crew is not retried through the Builder ID prompt its
    // organization cannot approve. Answers the job, which becomes the polled one.
    // 409 while another launch or sign-in is already running on it, 400 when the
    // job never created a crew (there is nothing to sign in).
    cloudLaunchSigninRestart: (id: string) =>
      post('/api/cloud/launch/' + encodeURIComponent(id) + '/signin/restart').then(j) as Promise<LaunchJob>,
    // Goes on to Connect without the Kiro sign-in, while a launch is signing in.
    // The gateway stops the remote login and marks the step skipped. 409 once
    // the launch is over or its crew is already registered.
    cloudLaunchSigninSkip: (id: string) =>
      post('/api/cloud/launch/' + encodeURIComponent(id) + '/signin/skip').then(j) as Promise<LaunchJob>,
    // The gateway resolves the stack from the tag but needs the launch's AWS
    // coordinates: a crew created under a non-default profile/region is invisible
    // to the default ones, so omitting them makes stop/start/destroy fail. destroy
    // also needs instance_id to drop the local Instances registration, otherwise
    // the crew keeps appearing in the list after its box is gone.
    cloudStop: (tag: string, coords?: CloudCoords) =>
      post('/api/cloud/' + encodeURIComponent(tag) + '/stop' + cloudQuery(coords)).then(j) as Promise<{ ok?: boolean }>,
    cloudStart: (tag: string, coords?: CloudCoords) =>
      post('/api/cloud/' + encodeURIComponent(tag) + '/start' + cloudQuery(coords)).then(j) as Promise<{ ok?: boolean }>,
    cloudDestroy: (tag: string, coords?: CloudCoords) =>
      del('/api/cloud/' + encodeURIComponent(tag) + cloudQuery(coords)).then(j) as Promise<{ ok?: boolean; unregistered?: boolean; source_removed?: boolean }>,
  }

  return { launcher }
}
