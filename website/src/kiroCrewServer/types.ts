/**
 * Wire shapes of the Kiro Crew Server's REST API (`/api/v1`), as
 * `docs/system-specs/modules/kirocrew-server.md` § 5 describes them and
 * `/api/v1/openapi.json` publishes them. Only the fields the portal reads are
 * typed; the server may send more.
 */

export type MemberRole = 'member' | 'admin'
export type MemberStatus = 'active' | 'disabled'

export interface ProviderInfo { id: string; name: string }

/** `GET /api/v1/info`: the product's name and how to sign in. */
export interface ServerInfo {
  api_version: number
  product_name: string
  public_url: string
  providers: ProviderInfo[]
  dev_login: boolean
  local_login: boolean
  setup_required: boolean
}

export interface Member {
  id: string
  email: string
  name: string
  role: MemberRole
  status: MemberStatus
  provider: string
  /** The identity provider's groups, refreshed at each sign-in. */
  groups: string[]
  /** The groups an admin put them in on this server, by name. */
  local_groups?: string[]
  created_at?: number
  last_seen_at?: number | null
}

/** A group an admin keeps on the server; shares and compute groups name it by `key` (`local:<name>`). */
export interface MemberGroup {
  id: string
  name: string
  key: string
  members: Person[]
  created_at?: number
  updated_at?: number
}

export interface Me { member: Member; csrf: string }

export interface Person { id: string; name: string; email: string }

export interface Directory { members: Person[]; groups: string[] }

/** `source`: made on the Keys page, or by a Kiro Crew client connecting (with its OS). */
export interface ApiToken {
  id: string
  name: string
  created_at: number
  expires_at: number | null
  last_used_at: number | null
  source?: 'key' | 'connect'
  platform?: 'windows' | 'macos' | 'linux' | null
}

/** A shared folder, or one chat shared on its own (`kind: 'session'`), as `GET /api/v1/folders` lists it. */
export interface SharedFolder {
  id: string
  kind: 'folder' | 'session'
  name: string
  owner: { id?: string; name: string; email?: string }
  mine: boolean
  pool_name: string | null
  lease_id: string | null
  lease_state: LeaseState | null
  runner_name: string | null
  updated_at: number
}

export interface Runner {
  id: string
  name: string
  labels: string[]
  capacity: number
  status: string
  info: Record<string, unknown>
  created_at: number
  last_seen_at: number | null
  load: number
  online: boolean
  /** The pool it enrolled into; absent for a runner registered outside a pool. */
  pool_name?: string | null
  pool_id?: string | null
  facts?: RunnerFacts
  draining?: boolean
  ephemeral?: boolean
  /** What an admin set on it: the isolations it is offered for. */
  settings?: { isolations?: RunnerIsolation[] }
  isolations?: RunnerIsolations
  /** The slots its CPU and memory suggest for what it is offered for. */
  recommended_capacity?: number | null
  /** Labels its pool gives every runner in it. */
  pool_labels?: string[]
  /** Tags its facts give it: os=, arch= and gpu. */
  tags?: string[]
  /** One runner's page: the leases it holds. */
  leases?: (RunnerLease & { owner_label?: string | null })[]
}

/** How a lease's commands run on a runner (`pools.runner_settings`). */
export type RunnerIsolation = 'container' | 'container_nested' | 'process'

export interface RunnerIsolations {
  /** What its agent can run; null when it never said. */
  supported: RunnerIsolation[] | null
  /** What placement may use it for. */
  offered: RunnerIsolation[]
  /** Whether an admin chose `offered` (else it is the agent's primary). */
  chosen: boolean
  /** How it gives a nested lease its own engine. */
  nested: 'sysbox' | 'podman' | 'privileged' | null
}

/** A change to one runner; `isolations: null` goes back to its primary. */
export interface RunnerChange { name?: string; capacity?: number; isolations?: RunnerIsolation[] | null; labels?: string[] }

/** One way to add runners: its files and the command that deploys them (`GET /admin/deploy-templates`). */
export type DeployTokenKind = 'registration' | 'enrollment' | 'scale'
export interface DeployTarget {
  id: string
  kind: 'static' | 'pool' | 'sandbox'
  platform: 'docker' | 'cli' | 'ec2' | 'ecs' | 'kubernetes' | CloudProvider
  tool: 'docker' | 'compose' | 'kirocrew' | 'cloudformation' | 'terraform' | 'helm' | 'e2b'
  command: string
  tokens: DeployTokenKind[]
  files: { path: string; content: string }[]
}
export interface DeployTemplates { targets: DeployTarget[]; placeholders: Record<DeployTokenKind, string> }

export interface RegistrationToken { token: string; command: string; docker_command?: string; expires_at: number }

export interface AuditEntry {
  id: number
  at: number
  actor: string | null
  actor_label?: string
  action: string
  target: string | null
  detail: Record<string, unknown> | null
}

export interface SettingsSectionInfo {
  id: string
  kind: 'config' | 'records'
  secret_paths: string[]
  source?: 'saved' | 'file' | 'default'
  file_sets?: boolean
  updated_at?: number | null
}

export interface SettingsList { sections: SettingsSectionInfo[]; bootstrap: Record<string, unknown> }

export interface StoredSecret { name: string; hint: string | null; updated_at: number }

/** A settings section's document: a plain JSON object the editors change in place. */
export type SettingsDoc = Record<string, unknown>

export interface SettingsView {
  definition: SettingsSectionInfo
  settings: SettingsDoc
  source: 'saved' | 'file' | 'default'
  file_sets: boolean
  updated_at: number | null
  updated_by: string | null
  secrets: Record<string, StoredSecret>
  urls?: { oidc_redirect_uri?: string; saml_acs_url?: string; saml_metadata_url?: string }
  /** What an unset number reads as, by the setting's name. */
  defaults?: Record<string, number>
}

export interface LocalAccount {
  member_id: string
  username: string
  email: string
  has_password: boolean
  created_at: number
  password_set_at: number | null
  member: Member | null
}

export interface PasswordLink { link: string; expires_at: number }

export interface SetupState { required: boolean; code_required: boolean; password_min_length: number }

/** What a runner says it is: `arch`, `os`, `os_version`, `cpu`, `memory_gb`, `gpu`. */
export type RunnerFacts = Record<string, unknown>

/** Online runners of one kind in a pool (`arm64 · macOS 15`), with their free slots. */
export interface PoolTarget { label: string; facts: RunnerFacts; runners: number; free: number }

/** A runner as a pool's administrator sees it. */
export interface PoolRunner extends Runner {
  pool_id: string | null
  facts: RunnerFacts
  draining: boolean
  ephemeral: boolean
  rotated_at: number | null
  /** Retired after a lease: it exits once idle and an autoscaler replaces it. */
  retiring?: boolean
}

/** What a pool does on a runner once a lease there ends for good. */
export interface PoolCleanupSettings { purge: boolean; retire_runners: boolean }

export interface PoolSettings {
  isolation: string
  strategy: string
  spill_at: number
  requires: Record<string, unknown>
  hold: { minutes: number; max_minutes: number; per_person: number }
  idle_minutes: number
  per_person: number
  autoscale: { min: number; max: number; spare: number; slots_per_runner: number }
  snapshots: { enabled: boolean; retention_days: number }
  aux: { enabled: boolean; per_person: number }
  everyone: boolean
  /** Labels every runner in the pool carries, beside its own. */
  labels?: string[]
  cleanup?: PoolCleanupSettings
}

export interface PoolDemand {
  active: number
  held: number
  waiting: number
  online_runners: number
  desired_slots: number
  desired_runners: number
  protected_runners: string[]
  protected_names?: string[]
  retired_names?: string[]
}

/** A runner pool: what a member sees, and (administrators) its settings, runners and demand. */
export interface Pool {
  id: string
  name: string
  /** The pool every hand-registered runner serves. */
  static?: boolean
  /** The pool members' own desktops serve: it keeps its own "everyone" rule. */
  desktop?: boolean
  runners_online: number
  capacity: number
  in_use: number
  free: number
  waiting: number
  held: number
  typical_wait_seconds: number | null
  targets: PoolTarget[]
  hold: { minutes: number; max_minutes: number; per_person: number }
  requires: Record<string, unknown>
  aux: { enabled: boolean; per_person: number }
  settings?: PoolSettings
  /** The sandbox service that starts its runners, or null when they enroll themselves. */
  cloud_provider?: CloudProvider | null
  members?: { type: string; id: string; label: string }[]
  runners?: PoolRunner[]
  demand?: PoolDemand | null
  created_at?: number
}

/** Runner pools shared with people under one name (`/admin/compute-groups`). */
export interface ComputeGroup {
  id: string
  name: string
  /** Every pool, made now or later. */
  all_pools: boolean
  pools: { id: string; name: string }[]
  /** One choice per OS and architecture when its runners are of several. */
  split: boolean
  everyone: boolean
  members: { type: 'member' | 'group'; id: string; label: string }[]
  /** The longest a lease through it stays once work stops, in minutes; 0 is each pool's. */
  max_idle_minutes: number
  /** What a member is offered now. */
  choices: { id: string; name: string; runners: number }[]
  created_at?: number
}

export interface ComputeGroupChange {
  name?: string
  all_pools?: boolean
  pools?: string[]
  split?: boolean
  everyone?: boolean
  members?: { type: 'member' | 'group'; id: string }[]
  max_idle_minutes?: number
}

export type PoolTokenKind = 'enroll' | 'scale'

/** What starts a pool's runners as sandboxes: a service speaking E2B's API, hosted E2B or a SPACE of one's own. */
export type CloudProvider = 'e2b'

/** Why the cloud sandbox loop stopped a sandbox. */
export type CloudStopReason = 'lifetime' | 'never_enrolled' | 'runner_revoked' | 'runner_gone' | 'lease_ended' | 'scale_in' | 'pool_removed' | 'turned_off'

/** What the cloud sandbox loop's last pass over a pool found and did. */
export interface PoolCloudStatus {
  checked_at: number | null
  error: string | null
  running: number
  booting: number
  wanted: number
  /** Asleep at the provider, each waiting for its chat. */
  suspended: number
  started: number
  stopped: number
  recent_stops: { sandbox: string; reason: CloudStopReason; at: number }[]
}

/** A pool whose runners a sandbox service starts, one lease each. */
export interface PoolCloud {
  provider: CloudProvider
  template: string
  api_url: string
  sandbox_domain: string
  /** A loopback address the provider's names connect to, skipping DNS. */
  connect_to: string
  cpu_count: number
  memory_mb: number
  max_lifetime_minutes: number
  /** Days an idle chat's sandbox stays suspended; 0 suspends none. */
  suspend_days: number
  suspend_per_person: number
  /** Days its snapshot is kept once the sandbox is gone; 0 saves none. */
  snapshot_days: number
  enabled: boolean
  key_set: boolean
  key_hint: string | null
  updated_at: number
  /** Only the server process running the sandbox loop has one. */
  status: PoolCloudStatus | null
}

export interface PoolCloudAnswer {
  cloud: PoolCloud | null
}

export interface PoolCloudChange {
  provider?: CloudProvider
  template: string
  api_url?: string
  sandbox_domain?: string
  connect_to?: string
  cpu_count?: number
  memory_mb?: number
  max_lifetime_minutes?: number
  suspend_days?: number
  suspend_per_person?: number
  snapshot_days?: number
  enabled?: boolean
  /** Write-only; left out keeps the saved key. */
  api_key?: string
}

export interface PoolToken {
  id: string
  pool_id: string
  kind: PoolTokenKind
  name: string
  labels: string[]
  created_at: number
  expires_at: number
  revoked_at: number | null
  last_used_at: number | null
  uses: number
  live: boolean
}

/** A new pool token: its secret is shown once, with the command or scale address that uses it. */
export interface NewPoolToken {
  token: PoolToken
  secret: string
  command?: string
  docker_command?: string
  scale_url?: string
  scaler_command?: string
  scaler_commands?: { ecs: string; ec2: string }
}

export type LeaseState = 'waiting' | 'starting' | 'active' | 'held' | 'saving' | 'parked' | 'ended' | 'failed'

/** A runner a person (or one of their agents) asked for. */
export interface RunnerLease {
  id: string
  kind: 'workspace' | 'aux'
  owner_id?: string
  label?: string
  pool_id: string | null
  pool_name: string | null
  pools?: string[]
  requires?: Record<string, unknown>
  runner_id: string | null
  runner_name: string | null
  runner_facts: RunnerFacts | null
  state: LeaseState
  detail: string
  hold_minutes: number
  hold_until: number | null
  requested_at: number
  started_at: number | null
  ended_at: number | null
  end_reason: string | null
  has_snapshot?: boolean
  parked_until: number | null
}

/** One pool in the metrics snapshot (`GET /api/v1/metrics`). */
export interface PoolMetrics {
  id: string
  name: string
  leases: Record<string, number>
  waiting: number
  oldest_wait_seconds: number
  runners: { online: number; busy: number; draining: number; offline: number }
  capacity_slots: number
  used_slots: number
  desired_runners: number
  wait_p50_seconds: number | null
  wait_p95_seconds: number | null
  waits_last_hour: number
}

export interface MetricsCounter { name: string; pool_id: string; label: string; value: number }

export interface MetricsSnapshot {
  pools: PoolMetrics[]
  snapshot_stored_bytes: number
  counters: MetricsCounter[]
  at: number
}

export interface MetricsToken {
  id: string
  name: string
  created_by: string
  created_at: number
  revoked_at: number | null
  last_used_at: number | null
}
