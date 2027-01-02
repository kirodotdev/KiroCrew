/**
 * Settings > Security and the credential vault: posture and stats, denied
 * commands, redaction allowed hosts, third-party app trust, registry git-identity
 * trust, the read-only governance policy, vault secrets, and the paid-AWS,
 * ssh-agent-forwarding and credential-redaction consents.
 */

import type { ClientTransport } from './transport'

/** One soft-confirm row as returned by GET /api/security/soft-confirm: a cloud
 *  CLI command that cannot be undone. `enabled` = it still asks before it runs. */
export interface SoftConfirmRow {
  id: string
  cli: string
  /** The program and service words, for example `aws s3`. */
  command: string
  /** The command paths after the service that cannot be undone. */
  verbs: string[]
  why: string
  source: string
  enabled: boolean
}

/** How far a narrower Always allow reaches: `exact` = this command as run,
 *  `root` = the program, service and verb with any arguments. */
export type SoftConfirmAllowScope = 'exact' | 'root'

/** One narrower allow the owner made. `words` are the parser's; `label` is how it reads. */
export interface SoftConfirmAllow {
  scope: SoftConfirmAllowScope
  rule: string
  words: string[]
  label: string
}

export interface SoftConfirmData {
  rows: SoftConfirmRow[]
  /** Settings' Turn all off is in force: every row is off unless turned back on one by one. */
  all_off: boolean
  /** The narrower allows the owner made from a card; absent reads as none. */
  allows?: SoftConfirmAllow[]
}

/** A built-in denied-command rule as returned by GET /api/security/denied-commands. */
export interface DeniedCommandRule {
  id: string
  pattern: string
  category: string
  description: string
  enabled: boolean
  pinned: boolean
  /** Why the rule is locked (forced-on, non-toggleable): 'floor' = enforced by
   *  an always-on floor built into Kiro Crew; 'policy' = pinned for every
   *  session by governance; 'profile' = pinned only by a governance profile, so
   *  enforced only for sessions bound to it: `enabled` is the owner's own
   *  choice, an off rule can be turned on, and an on one cannot be turned off;
   *  null/absent = freely toggleable. Additive — `pinned` is true for any
   *  governance pin, ceiling or profile. */
  lock_reason?: 'floor' | 'policy' | 'profile' | null
  /** Where the rule came from: 'builtin' = shipped in Kiro Crew's catalog;
   *  'edition' = contributed by a composed edition through the `denied_rules`
   *  seam. Edition rules ship off like built-in ones and are freely toggleable (never locked),
   *  and are grouped by their own `category`, so the panel needs no special
   *  case. Optional so an older gateway's response still type-checks. */
  source?: 'builtin' | 'edition'
  /** The rule's scope stop: it applies from Normal up to this mode; 'off' when it
   *  is off. Optional so an older gateway's response still type-checks. */
  scope?: DenyScopeStop
  /** True when the rule has no override card (a floor, a pin, a self-guard or
   *  overlay rule): it refuses in every mode and has no stop to move. */
  scope_fixed?: boolean
  /** The lowest stop the organization's policy lets the rule sit at while it is
   *  on ('normal' when the policy sets none); Off stays open. */
  scope_min?: DenyScopeStop
  /** The highest stop the rule can sit at. Optional: an older gateway omits it,
   *  and every stop is then open. */
  scope_max?: DenyScopeStop
  /** True for a rule held for a person (a disk or home wipe, a protected push, a
   *  reverse shell): it asks on every call in every mode, so it is only on or off. */
  scope_held?: boolean
  /** For each stop, the `scope` this row shows once "Set all rules" moved every
   *  rule there: a rule sharing a pattern shows the strictest of them. Optional:
   *  an older gateway omits it. */
  scope_after?: Partial<Record<DenyScopeStop, DenyScopeStop>>
  /** For each stop, whether a policy minimum sets the stop `scope_after` names
   *  for it, read the way the gate reads every rule the pattern names. Optional:
   *  an older gateway omits it. */
  scope_after_held?: Partial<Record<DenyScopeStop, boolean>>
}

/** A rule's scope stop, lowest first: the order of the Settings slider. */
export const DENY_SCOPE_STOPS = ['off', 'normal', 'approve_for_me', 'trust', 'yolo'] as const
export type DenyScopeStop = typeof DENY_SCOPE_STOPS[number]

/** A user-authored denied-command pattern. */
export interface DeniedUserRule {
  id: string
  pattern: string
  enabled: boolean
  /** Operator prose shown in the refusal when this rule fires. Optional: rules
   *  added before the field existed, and rules added without one, omit it. */
  note?: string
  /** True when the gate checks this pattern only within the first 2,000
   *  characters of a command. Optional: an older gateway omits it. */
  capped?: boolean
  /** As on DeniedCommandRule. */
  scope?: DenyScopeStop
  scope_fixed?: boolean
  scope_min?: DenyScopeStop
  scope_max?: DenyScopeStop
  scope_held?: boolean
  scope_after?: Partial<Record<DenyScopeStop, DenyScopeStop>>
  scope_after_held?: Partial<Record<DenyScopeStop, boolean>>
}

/** What a paid AWS service would bill, and whether the operator confirmed it. */
export interface AwsConsentStatus {
  service: string
  serviceLabel: string
  /** Configured profile name. Empty means the provider's own default chain. */
  profile: string
  /** Human-readable rendering of `profile` for display. */
  credentialSource: string
  region: string
  account: string
  arn: string
  identityResolved: boolean
  identityDetail: string
  /** The credentials did not work, so a new sign-in may help. */
  signIn?: boolean
  granted: boolean
  /** Operator-facing explanation when `granted` is false. */
  reason: string
  /** True when this GET withdrew a stale grant because the account changed. */
  revokedOnAccountChange: boolean
  grant: { account: string; region: string; profile: string; granted_at: string } | null
}

/** The owner's consent to forward the host's ssh-agent socket into sessions
 *  (Settings > Security > SSH agent). `granted` is the position as RECORDED by
 *  the backend, read fail-closed (a missing or unparseable record is `false`).
 *  `socket_present` reports whether a new session would have an ssh-agent
 *  socket to forward, so the panel can say "no ssh-agent detected" rather than
 *  offering a grant that would forward nothing. */
export interface SshAgentConsentStatus {
  granted: boolean
  granted_at: string | null
  socket_present: boolean
  /** The separate grant that keeps a Coder workspace's variables in what agents
   *  run; optional because an older gateway does not send it. */
  coder_agent_env?: { present: boolean; granted: boolean }
  /** True when EVERY new session keeps the socket WITHOUT this grant: the
   *  configured sandbox level leaves `~/.ssh` readable and no harness's
   *  credential mask hides it. The card then says so beside "Not allowed" and its
   *  remove button; one masking harness makes the grant matter and this is false. */
  forwarded_without_consent: boolean
  /** Every harness the verdict covers, config id -> operator-facing name;
   *  optional because an older gateway does not send it. */
  harness_labels?: Record<string, string>
  /** The harnesses this gateway is set up to run (`agent.acp_backend`,
   *  `agent.member_acp_backend`, the harness each crewmate runs on), config ids,
   *  sorted. The card names these, and no other harness, under the group each
   *  falls in; optional because an older gateway does not send it. */
  configured_harnesses?: string[]
  /** The harnesses whose new sessions keep the socket WITHOUT this grant at the
   *  configured sandbox level (sorted ids). Empty: the grant decides for every
   *  harness. The card names them so removing it is not read as stopping those. */
  forwarded_harnesses: string[]
}

/**
 * The owner's one credential-redaction setting (Settings > Security > Redaction), the
 * whole body of GET and PUT `/api/security/credential-redaction`. `enabled` is the
 * position in force, which the backend reads as `true` when the record cannot be read
 * or a governance policy keeps redaction on; `changed_at` is empty until the owner has
 * flipped it at least once. `locked_by_policy` is true on a governed host whose policy
 * keeps redaction on: the PUT refuses an OFF there (403
 * `credential_redaction_locked_by_policy`), so the dashboard locks the toggle.
 */
export interface CredentialRedactionState {
  enabled: boolean
  changed_at: string
  locked_by_policy: boolean
  /** True when no policy term can lift that lock (LTS, no enterprise term). */
  locked_by_edition?: boolean
}

/** One `(server, tool, field)` MCP message-body field. */
export interface McpBodyFieldRow {
  server: string
  tool: string
  field: string
}

/** The MCP message-body fields: reviewed defaults, owner-added rows, and the
 *  fields the tool_input gate recently refused for size. */
export interface McpBodyFieldsData {
  defaults: McpBodyFieldRow[]
  owner: Array<McpBodyFieldRow & { added_at: string }>
  refused: Array<McpBodyFieldRow & { refused_at: string }>
}

/** The two config paths `/api/security/safety-switches` reads and writes. */
export type SafetySwitchKey = 'mcp.protect_kiro_permission_rules' | 'mcp.honour_auto_approve'

/**
 * The owner's MCP safety switches (Settings > Security > Safety switches).
 * `enabled` is the configured value; `in_force` is what the gate that reads it
 * sees now, which differs only when `degraded` (the config could not be read in
 * full) makes that gate fall back.
 */
export interface SafetySwitchesState {
  degraded: boolean
  switches: { key: SafetySwitchKey; enabled: boolean; in_force: boolean }[]
}

/** Full denied-commands snapshot returned by every denied-commands endpoint. */
export interface DeniedCommandsData {
  builtins: DeniedCommandRule[]
  user_added: DeniedUserRule[]
  disable_all: boolean
  effective_count: number
  governance_locked: boolean
}

/** Serialized effective control for one governed scope (archetype-specific). */
export interface GovernanceScopeDetail {
  /** ruleset / scopedmap-members / capability-inner: the set MODE plus how many
   *  entries it holds. POSTURE ONLY — the endpoint deliberately never sends the
   *  rule CONTENTS (allow/deny globs, command patterns) to the browser, because
   *  the dashboard is reachable by the agent's own Playwright tooling and the
   *  exact deny patterns are the security ceiling the agent is fenced from. The
   *  human operator reads the authoritative rules from the policy files directly. */
  mode?: string
  allow_count?: number
  deny_count?: number
  /** ruleset intersection (allow∩ that can't flatten): the composed halves. */
  components?: GovernanceScopeDetail[]
  /** ordinal: the enforced floor value + its strictness scale. */
  scale?: string
  floor?: string
  /** capability: on/off + inner allowlists (e.g. spawn→agents). */
  enabled?: boolean
  inner?: Record<string, GovernanceScopeDetail>
  /** scopedmap (channels): allowed members + per-member posture. */
  members?: GovernanceScopeDetail
  posture?: Record<string, Record<string, GovernanceScopeDetail>>
}

/** One row of the effective governance ceiling for a single scope. */
export interface GovernanceScope {
  scope: string
  archetype: 'ruleset' | 'ordinal' | 'capability' | 'scopedmap'
  /** false = neither policy nor profile governs it → the scope permits. */
  governed: boolean
  source: 'policy' | 'profile' | 'policy+profile' | 'ungoverned'
  /** WHOSE ceiling this row describes, so a host-only pin is not read as
   *  install-wide. `host_profile` = the host-surface profile contributes, so the
   *  value is that ONE surface's posture (the host profile disables cron and
   *  messaging because the host process performs neither; the cron and messaging
   *  surfaces enable them under their own profiles). `policy_wide` = policy alone
   *  governs, which applies to every surface. Absent/'' = ungoverned. */
  scope_note?: '' | 'host_profile' | 'policy_wide'
  detail: GovernanceScopeDetail
}

/** Central-policy-distribution posture, from the `distribution` key of
 *  GET /api/governance/policy.
 *
 *  POSTURE ONLY, and one field more strictly than the rest of that payload: the
 *  producer reports the source's SCHEME and never its URL, because the endpoint is
 *  the fleet's control plane and the dashboard is reachable by the agent's own
 *  browser tooling. Every value is a number, a boolean, or a machine-readable enum,
 *  so the dashboard renders translated text and no English arrives in the JSON body.
 *
 *  Only `configured` is guaranteed: the producer's fail-safe path answers
 *  `{configured: false}` alone when the posture itself could not be resolved, so
 *  every other field is optional and a reader must treat absence as unknown rather
 *  than as a zero. */
export interface GovernanceDistributionData {
  /** Whether this host fetches its ceiling from a central source at all. False
   *  also covers "could not tell" — pair it with `error_code`. */
  configured: boolean
  /** URL scheme of the source (`https`, `file`, `http`), never the URL. '' when
   *  unconfigured. */
  source_scheme?: string
  /** Seconds between background re-fetches, already clamped to the polling floor.
   *  0 = fetched at boot only. */
  refresh_interval_seconds?: number
  /** The fleet's staleness bound on the cached copy. 0 = no bound. */
  max_cache_age_seconds?: number
  /** What the host does when no ceiling can be established: refuse to start, or
   *  fall through to the next policy tier and report a governance incident. */
  on_unavailable?: 'fail_closed' | 'degrade' | ''
  /** Whether the background poll loop is alive in this process. */
  refresher_running?: boolean
  /** Whether a last-known-good copy recorded against THIS source is on disk. */
  cache_present?: boolean
  /** Age of that copy in seconds; null when there is none. */
  cache_age_seconds?: number | null
  /** Outcome of the most recent background refresh. '' before the first one. */
  last_refresh_status?: 'not_configured' | 'unchanged' | 'applied' | 'rejected' | 'unreachable' | ''
  /** Seconds since that refresh; null when none has run. */
  last_refresh_age_seconds?: number | null
  /** Why the posture could not be resolved, as an enum the dashboard maps to
   *  translated copy. '' when nothing went wrong. */
  error_code?: 'misconfigured' | ''
}

/** GET /api/governance/policy — the read-only effective ceiling across scopes. */
export interface GovernancePolicyData {
  /** Policy schema version, or null when no enterprise ceiling is present. */
  version: number | null
  /** Whether a Level-1 enterprise ceiling is in effect at all. */
  has_policy: boolean
  /** The bound host-surface profile name, or null. */
  profile: string | null
  /** The surface this snapshot resolved (always "host"); narrower per-surface/
   *  app/task profiles can tighten a scope further at runtime. */
  surface?: string
  /** Surfaces OTHER than host that carry their own bound profile — names only.
   *  Rendered so a reader can see that a host row's "disabled" is one surface's
   *  posture, not the whole install's. */
  other_bound_surfaces?: string[]
  /** True when the resolved profile is a deny-all fallback because the file
   *  could not be read or parsed — enforcement is correct (fail-closed) but the
   *  operator should know the ceiling is synthetic, not intentional. */
  fallback_profiles?: string[]
  /** Capability scopes a profile names that this build does not register —
   *  typically scopes a companion edition adds, though a misspelled scope key
   *  lands here too. Keyed by profile stem, sorted scope names as values;
   *  present only for profiles carrying such scopes, and deliberately NOT
   *  narrowed to the host profile — every loaded profile reports. Producer:
   *  the governance security payload (PR #5544). Tolerated at load time and
   *  inert in this build. */
  unknown_profile_scopes?: Record<string, string[]>
  /** Where the ceiling itself comes from, when a central source publishes it.
   *  Present on BOTH the normal and the fail-safe snapshot, so a host whose first
   *  fetch has not landed — `has_policy: false`, `profile: null` — can still be told
   *  apart from a host that has no enterprise ceiling at all. */
  distribution?: GovernanceDistributionData
  /** True when governance resolution failed — the viewer shows a soft notice. */
  unavailable: boolean
  scopes: GovernanceScope[]
}

/** One concrete element behind a security-posture count. */
export interface PostureItem {
  /** What the control covers — a blocked path, a redaction sink, a credential family. */
  label: string
  /** Optional "how/where" secondary text. */
  detail: string
}

/** One expandable security control from GET /api/security/posture.
 *
 *  POSTURE ONLY, by the same contract as the governance viewer: items are public
 *  control definitions (blocked path patterns, redaction sink modules, credential
 *  FAMILY names) and derived counts — never credential material, governance rule
 *  contents, or user data. `count` is `items.length` server-side, so a pill can
 *  never drift from the list it summarizes. */
export interface PostureControl {
  key: string
  label: string
  /** Noun for the count, e.g. "output paths" — rendered as `${count} ${unit}`. */
  unit: string
  summary: string
  /** Repo-relative path of the module that enforces the control. */
  source: string
  /** null when the control could not be resolved (see `unavailable`). */
  count: number | null
  items: PostureItem[]
  /** True when this control's detail could not be resolved; the rest still render. */
  unavailable: boolean
  /** Why the security log is dropping events right now. Sent on `audit_surfaces`
   *  only, and only while it is; a gateway that predates the field never sends it. */
  recording_problem?: string
  /** What was seen when the last entry the gateway knew is gone from the security log.
   *  Sent on `audit_surfaces` only, until a person confirms it in a terminal. */
  history_notice?: string
}

/** What the process sandbox does to a new session's process, as the gateway's
 *  spawn path decides it (`sandbox.applied_sandbox_state`). The panel shows this
 *  verdict and derives nothing from the stored setting. */
export interface SandboxPosture {
  /** `enforced`: a sandbox confines the process. `off`: the tier in force is off.
   *  `unenforced`: a tier is set, the host cannot build a sandbox and the process
   *  runs without one. `refused`: a tier is set, the host cannot build one and the
   *  process does not start. */
  state: 'enforced' | 'off' | 'unenforced' | 'refused'
  /** The tier in force: `off`, `standard`, `cc` or `strict`. */
  tier: string
  /** A governance floor put the tier above the stored setting. */
  raised_by_policy: boolean
}

/** GET /api/security/posture — expandable detail behind every posture count. */
export interface SecurityPostureData {
  controls: PostureControl[]
  /** Flat `key → count` map for callers that only need the pill values. */
  counts: Record<string, number | null>
  /** `null` when the gateway could not read it. OPTIONAL: a gateway that
   *  predates the field sends none. Either way the row names no state. */
  sandbox?: SandboxPosture | null
}

/**
 * GET /api/security/trusted-apps — per-app grants that let a third-party app
 * run its own code (Python in-process, its own backend, manifest shell
 * commands).  Third-party app code is refused by default; a grant is made for
 * ONE app at a time from the trust-consent modal, so `apps` is the explicit
 * allow list and `allowAll` is the separate blanket escape hatch.
 */
export interface TrustedAppsData {
  /** Grants the execution gate ACTUALLY enforces (valid app names, sorted). */
  apps: string[]
  /**
   * Entries stored in `config.json` that the gate IGNORES because they fail the
   * app-name charset — a hand-edited config can hold `LD-App`, `ld-app ` with a
   * trailing space, a fullwidth homoglyph, `..` or `*`. They must render
   * separately from `apps`: folded in, the panel claims trust that does not
   * exist and the user cannot tell why their app is still blocked.
   */
  ineffective: string[]
  /** Blanket grant — trusts every third-party app, present or future. */
  allowAll: boolean
}

/**
 * DELETE /api/security/trusted-apps/{name} — the refreshed snapshot PLUS whether
 * the revoke also had to DISABLE the app. Revoking trust has to stop the app's
 * code from running, so the backend disables a currently-enabled app in the same
 * transaction; the UI must say so, otherwise an app silently stops working.
 */
export interface TrustedAppsRevokeResult extends TrustedAppsData {
  disabled: boolean
}

/**
 * One operator-configured app registry, as `GET /api/security/trusted-registries`
 * reports it.
 *
 * `repo` is the credential-free clone URL and is the row's IDENTITY: both writes
 * take it, never `name`, because a display name is index content the registry
 * author controls while the URL is what the operator typed.
 *
 * Build-pinned registries are never in this list. They are trusted by the build
 * itself, so a row offering to grant or revoke them would describe a decision the
 * operator does not own.
 */
export interface TrustedRegistryRow {
  name: string
  repo: string
  branch: string
  host: string
  trusted: boolean
  /**
   * Whether a stored grant names this row's repository, read straight off the
   * keystone and INDEPENDENT of `served`. A row can be granted and then dropped
   * by the merge (an operator adds a same-name registry): its grant is dormant
   * and re-arms when the collision resolves, so the panel offers Revoke on any
   * granted row (served or not) and Grant only on a served, ungranted row. A
   * corrupt keystone reads as no grants, so every row is `false` until it is fixed.
   */
  granted: boolean
  /**
   * Whether the pipeline actually serves this row. A hand-added row whose name
   * is contested by a build-pinned registry is dropped by the merge and served by
   * neither — its apps are not listed, so `trusted` is always `false` for it
   * regardless of any grant.
   */
  served: boolean
  /**
   * When `served` is `false`, which exclusion applied: `pinned_name` (the name is
   * claimed by a build-pinned registry) or `not_configured` (a stored grant whose
   * config row was removed by a direct `config.json` edit, so no row names it —
   * the snapshot lists it anyway, `granted: true`, so it can be revoked). Absent
   * when served.
   */
  not_served_reason?: 'pinned_name' | 'not_configured'
}

/**
 * GET /api/security/trusted-registries — which hand-added registries may clone
 * with the operator's own git identity.
 *
 * Like denied-commands and trusted-apps, both writes answer with the full
 * refreshed snapshot so a caller seeds its query cache from the response instead
 * of re-fetching.
 */
export interface TrustedRegistriesData {
  registries: TrustedRegistryRow[]
  /**
   * True when `registry_trust.json` is corrupt (bad JSON, unknown version, wrong
   * `owner_trusted` shape). The runtime fails closed on a corrupt store, so every
   * row is untrusted until the operator fixes or deletes the file; this flag lets
   * the Security page render a notice instead of a healthy-looking all-untrusted
   * list. Absent when the store is healthy.
   */
  corrupt?: boolean
  /** The corrupt-store error detail, present only alongside `corrupt: true`. */
  corrupt_detail?: string
  /** The damaged file's absolute path, present only alongside `corrupt: true`. */
  corrupt_path?: string
}

/** One credential the gateway knows how to use by name, as `GET /api/secrets`
 *  reports it. `host` is present only for a per-host credential. */
export interface ManagedSecret {
  name: string
  kind: string
  host?: string
}

/** What `GET /api/secrets` answers with.
 *
 *  Values are never on this wire: the vault is write-only to the dashboard, so
 *  the list carries NAMES plus the catalog rows that describe them.
 *
 *  Typed HERE rather than in the panel that renders it because the request
 *  belongs on this transport. The panel used to issue its own `fetch`, which
 *  reached none of the recovery `j` runs, so an expired session read a bare
 *  status code with no way to sign back in (#12240).
 */
/** What a vault entry holds. `secret` is one value (every entry stored before
 *  item types existed); `login` is a website credential; `note` is text. */
export type SecretItemType = 'secret' | 'login' | 'note'

/** The fields a typed write carries. Validation lives on the server
 *  (`secrets/items.py`); a refusal comes back as a 400 with a `code`. Updating
 *  an item of the same type, a password, `notes` or `text` left out
 *  keeps its stored value. `notes` sent as `''` is cleared; a password or
 *  `text` sent as `''` is refused, because both are required. */
export type SecretItemFields =
  | { value: string }
  | { username?: string; password?: string; urls?: string[]; notes?: string }
  | { text?: string }

/** The typed body of `POST /api/secrets`. */
export interface SecretItemBody {
  type: SecretItemType
  fields: SecretItemFields
}

/** The part of a login a listing may show. Never a password, seed or note. */
export interface SecretLoginPublicFields {
  username: string
  urls: string[]
}

/** One stored entry as `GET /api/secrets` lists it. `fields` is present on a
 *  login only; `corrupt` marks an entry whose ciphertext authenticated but whose
 *  content is not the object its type promises. */
export interface SecretListItem {
  name: string
  type: SecretItemType
  revision: string
  updated_at?: string
  fields?: SecretLoginPublicFields | Record<string, never>
  corrupt?: boolean
}

export interface SecretsListResponse {
  names: string[]
  /** Every stored entry with its type; `names` is the same set, for callers
   *  that predate item types. */
  items?: SecretListItem[]
  managed: ManagedSecret[]
  /** Stored names the gateway currently ignores, with the reason. Absent when
   *  every stored name is live. */
  unused?: Array<{ name: string; reason: 'wakatime_disabled' | 'jira_multi_host' | 'jira_host_precedence' }>
  /** The managed catalog could not be read. Carried on a 200: the stored names
   *  are still authoritative, so this is a warning beside a good list rather
   *  than a failed request. */
  managed_error?: boolean
  /** Name -> the `YYYY-MM-DD` date the owner means to rotate it by. Absent when
   *  no entry carries one. */
  rotate_by?: Record<string, string>
}

/** Which kind of place references a vault item (`secrets_usage.py`). */
export type SecretUsageKind =
  | 'mcp_server'
  | 'env_file'
  | 'cron_job'
  | 'setting'
  | 'connection'
  | 'integration'
  | 'approved_api'
  | 'sprites_profile'

/** One place that would read a vault item: its kind, its own name (server,
 *  file, job or setting) and the key holding the reference. Never a value. */
export interface SecretUsagePlace {
  kind: SecretUsageKind
  name: string
  key: string
}

/** What `GET /api/secrets/usage` answers with. An item absent from `usage` has
 *  no use found in the scanned places; a kind in `incomplete` could not be read. */
export interface SecretsUsageResponse {
  usage: Record<string, SecretUsagePlace[]>
  incomplete: SecretUsageKind[]
}

/** One changed key in a settings file edited outside the dashboard. `before` /
 *  `after` are present only when the value cannot carry a credential; `redacted`
 *  marks a value the gateway withheld. */
export interface ConfigPendingChange {
  path: string[]
  change: 'added' | 'removed' | 'changed'
  before?: unknown
  after?: unknown
  redacted?: true
}

/** A sealed settings file whose on-disk edit is waiting for the owner. */
export interface ConfigPendingLeaf {
  leaf: string
  /** Identity of the reviewed on-disk version; echoed back on Apply/Discard. */
  signature: string
  /** False when the edited file is not valid JSON: it can only be discarded. */
  disk_valid: boolean
  /** True when the file was deleted (or cannot be read): Discard puts it back. */
  removed?: boolean
  changes: ConfigPendingChange[]
  truncated: boolean
}

/** GET /api/security/config-pending, and the answer to every write there. */
export interface ConfigPendingData {
  enforcing: boolean
  count: number
  pending: ConfigPendingLeaf[]
}

/** Bots that something outside the dashboard took out of the settings. */
export interface BotsMissingLoss {
  /** When it was found; names this loss in both answers. */
  at: string
  before: number
  now: number
  /** When the earlier settings took effect; null when that version is gone. */
  since: string | null
  /** The version in effect now; echoed back on Put back. */
  over: string
  /** True when the settings changed again after the loss. */
  changed_since: boolean
  /** Whether a put back could be undone; false while an outside edit waits for review. */
  can_undo: boolean
}

/** GET /api/security/bots-missing, and the answer to the writes there. */
export interface BotsMissingData {
  loss: BotsMissingLoss | null
  /** Put back only: whether it can be undone. */
  undo?: boolean
}

export function createSecurityEndpoints({ get, post, put, del, patch, j, jfetch: fetch, jConfigPending }: ClientTransport) {
  const posture = {
    // Counts are derived server-side from the controls they describe, so a null
    // means "temporarily unresolvable", never "zero".
    securityStats: () => get('/api/security/stats').then(j) as Promise<{ denied_commands: number | null; suspicious_patterns: number | null; tool_schemas: number | null; redaction_paths: number | null }>,
    securityPosture: () => get('/api/security/posture').then(j) as Promise<SecurityPostureData>,
  }

  const policies = {
    // Denied commands (Settings → Security). Every endpoint returns the full
    // refreshed snapshot so callers can seed their query cache from the response.
    deniedCommands: () => get('/api/security/denied-commands').then(j) as Promise<DeniedCommandsData>,
    // Soft confirm (Settings → Security): irreversible cloud commands that ask once.
    softConfirm: () => get('/api/security/soft-confirm').then(j) as Promise<SoftConfirmData>,
    setSoftConfirmRow: (id: string, enabled: boolean) =>
      patch('/api/security/soft-confirm/' + encodeURIComponent(id), { enabled }).then(j) as Promise<SoftConfirmData>,
    /** Turn all on (`true`) or Turn all off (`false`) in one write. */
    setSoftConfirmAll: (enabled: boolean) =>
      patch('/api/security/soft-confirm-all', { enabled }).then(j) as Promise<SoftConfirmData>,
    /** Always allow this exact command or this root command. The server parses
     *  `command` itself; the stored words are never the caller's. */
    addSoftConfirmAllow: (add: { scope: SoftConfirmAllowScope; rule: string; command: string }) =>
      patch('/api/security/soft-confirm-allows', { add }).then(j) as Promise<SoftConfirmData>,
    removeSoftConfirmAllow: (remove: { scope: SoftConfirmAllowScope; rule: string; words: string[] }) =>
      patch('/api/security/soft-confirm-allows', { remove }).then(j) as Promise<SoftConfirmData>,
    toggleBuiltinDeniedCommand: (id: string, enabled: boolean) =>
      patch('/api/security/denied-commands/builtins/' + encodeURIComponent(id), { enabled }).then(j) as Promise<DeniedCommandsData>,
    /** Move the named rules to *scope*; with no ids, every rule with a stop. */
    setDeniedCommandScope: (scope: DenyScopeStop, ids?: string[]) =>
      patch('/api/security/denied-commands/scope', ids ? { scope, ids } : { scope }).then(j) as Promise<DeniedCommandsData>,
    setDeniedCommandsDisableAll: (value: boolean) =>
      patch('/api/security/denied-commands/disable-all', { value }).then(j) as Promise<DeniedCommandsData>,
    addUserDeniedCommand: (pattern: string, note = '') =>
      post('/api/security/denied-commands/user', { pattern, note }).then(j) as Promise<DeniedCommandsData>,
    toggleUserDeniedCommand: (id: string, enabled: boolean) =>
      patch('/api/security/denied-commands/user/' + encodeURIComponent(id), { enabled }).then(j) as Promise<DeniedCommandsData>,
    // Same route as the toggle. Sets only the fields given; the server checks
    // each exactly as an add does.
    editUserDeniedCommand: (id: string, fields: { pattern?: string; note?: string }) =>
      patch('/api/security/denied-commands/user/' + encodeURIComponent(id), fields).then(j) as Promise<DeniedCommandsData>,
    deleteUserDeniedCommand: (id: string) =>
      del('/api/security/denied-commands/user/' + encodeURIComponent(id)).then(j) as Promise<DeniedCommandsData>,
    // Blocked link cards: the per-workspace allowed-host list (Settings → Security →
    // Redaction). Every route is owner-only.
    redactionAllowedHosts: () =>
      get('/api/redaction/allowed-hosts').then(j) as Promise<{ workspaces: Record<string, string[]> }>,
    redactionAllowHost: (slot: string, host: string) =>
      post('/api/redaction/allowed-hosts', { slot, host }).then(j) as Promise<{ ok: boolean; workspace: string }>,
    redactionRevokeHost: (workspace: string, host: string) =>
      del(`/api/redaction/allowed-hosts?workspace=${encodeURIComponent(workspace)}&host=${encodeURIComponent(host)}`)
        .then(j) as Promise<{ ok: boolean; removed: boolean }>,
    // Third-party app trust (Settings → Security). Like denied-commands, every
    // endpoint returns the full refreshed snapshot so callers can seed the query
    // cache from the mutation response instead of re-fetching.
    listTrustedApps: () => get('/api/security/trusted-apps').then(j) as Promise<TrustedAppsData>,
    trustApp: (name: string, repository?: string) =>
      post(
        '/api/security/trusted-apps/' + encodeURIComponent(name),
        repository ? { repository } : undefined,
      ).then(j) as Promise<TrustedAppsData>,
    // Returns the snapshot PLUS `disabled` — revoking trust also disables an app
    // that is currently enabled, so its code stops running immediately.
    untrustApp: (name: string) =>
      del('/api/security/trusted-apps/' + encodeURIComponent(name)).then(j) as Promise<TrustedAppsRevokeResult>,
    setTrustAllApps: (value: boolean) =>
      put('/api/security/trusted-apps/allow-all', { value }).then(j) as Promise<TrustedAppsData>,
    // Registries trusted with the operator's git identity (Settings → Security).
    // Same snapshot-returning shape as trusted-apps above, and the same reason:
    // the panel applies the response rather than issuing a second read.
    //
    // `repo` travels in the body on both writes, and it is the credential-free
    // URL the operator configured — not the registry's own display name, which
    // is index content its author controls.
    listTrustedRegistries: () =>
      get('/api/security/trusted-registries').then(j) as Promise<TrustedRegistriesData>,
    grantTrustedRegistry: (repo: string) =>
      post('/api/security/trusted-registries', { repo }).then(j) as Promise<TrustedRegistriesData>,
    // Idempotent: revoking an already-untrusted registry answers the same
    // snapshot, so a double click cannot leave the panel in a wrong state.
    revokeTrustedRegistry: (repo: string) =>
      post('/api/security/trusted-registries/revoke', { repo }).then(j) as Promise<TrustedRegistriesData>,
    // Read-only governance policy viewer (Settings → Security). No write path —
    // the enterprise ceiling is file-authored and un-editable via the UI.
    governancePolicy: () => get('/api/governance/policy').then(j) as Promise<GovernancePolicyData>,
  }

  const secrets = {
    /** Vault secret NAMES (values are never exposed). Same endpoint the Settings
     * Secrets panel reads.
     *
     * On `get` rather than a bare `fetch` so the request carries `X-Session-Key`
     * and the server-side ephemeral gate always runs, matching every other method
     * here. */
    secretsList: () => get('/api/secrets').then(j) as Promise<SecretsListResponse>,
    /** Where each stored item is referenced, by place name only. */
    secretsUsage: () => get('/api/secrets/usage').then(j) as Promise<SecretsUsageResponse>,
    /** Store a vault secret under *name*, replacing any current value. A string
     *  stores a plain secret; a `SecretItemBody` stores a typed item (login,
     *  note) and the server validates its fields.
     *
     *  On this transport rather than the Secrets panel's own `fetch`, which is what
     *  every sibling settings panel already does and what the panel gains by it:
     *  the `X-Session-Key` header, `checkSessionExpired`'s silent refresh and
     *  re-auth banner, and an `ApiError` whose message is the sign-in instruction
     *  instead of the gateway's cryptographic reason. Raw `fetch` reaches none of
     *  that, so an expired session was shown a bare status code and offered only a
     *  retry that could not succeed (#12240). */
    secretsSave: (name: string, value: string | SecretItemBody, rotateBy?: string) =>
      post('/api/secrets', {
        name,
        ...(typeof value === 'string' ? { value } : value),
        // Sent only when set: a save without a date stores none, as before.
        ...(rotateBy ? { rotate_by: rotateBy } : {}),
      }).then(j),
    /** Remove a vault secret by name. Same transport reason as `secretsSave`. */
    secretsDelete: (name: string) => del('/api/secrets/' + encodeURIComponent(name)).then(j),
  }

  const consents = {
    // Paid-AWS-service consent (Amazon Polly for TTS, Amazon Transcribe for STT).
    // The GET reports what would be billed AND performs the identity probe, so it
    // is the call that surfaces the account before the operator agrees to it.
    // `fresh` asks AWS again instead of taking the answer of the last 30 seconds.
    awsConsent: (service: string, target?: { profile: string; region: string }, fresh = false) =>
      fetch('/api/aws/consent?service=' + encodeURIComponent(service)
        // bedrock-kb only: the target lives in the add-source form until the
        // source is saved, so the card probes the requested target explicitly.
        // Both fields must be real strings — a malformed target is dropped
        // rather than serialized into the URL.
        + (target && typeof target.profile === 'string' && typeof target.region === 'string'
          ? '&profile=' + encodeURIComponent(target.profile) + '&region=' + encodeURIComponent(target.region)
          : '')
        + (fresh ? '&fresh=1' : '')
      ).then(j) as Promise<AwsConsentStatus>,
    grantAwsConsent: (service: string, shown: { profile: string; region: string; account: string }, target?: { profile: string; region: string }) =>
      post('/api/aws/consent', {
        service,
        // Echo back exactly what was on screen. The backend rejects a mismatch, so
        // a confirmation can only ever apply to the account the operator read.
        expectedProfile: shown.profile,
        expectedRegion: shown.region,
        expectedAccount: shown.account,
        ...(target ? { targetProfile: target.profile, targetRegion: target.region } : {}),
      }).then(j) as Promise<{ ok?: boolean; error?: string; code?: string; identityDetail?: string }>,
    revokeAwsConsent: (service: string) =>
      del('/api/aws/consent?service=' + encodeURIComponent(service)).then(j) as Promise<{ ok?: boolean; removed?: boolean }>,

    // SSH agent forwarding consent (Settings > Security > SSH agent). Three
    // explicit verbs: the handler applies the owner gate per verb. POST records
    // the grant directly (owner-gated, like the paid-AWS consent); DELETE
    // withdraws it.
    sshAgentConsent: () =>
      fetch('/api/ssh-agent/consent').then(j) as Promise<SshAgentConsentStatus>,
    grantSshAgentConsent: () =>
      post('/api/ssh-agent/consent').then(j) as Promise<{ granted: boolean; granted_at: string }>,
    revokeSshAgentConsent: () =>
      del('/api/ssh-agent/consent').then(j) as Promise<{ granted: boolean }>,
    grantCoderAgentEnv: () =>
      post('/api/ssh-agent/consent?grant=coder_agent_env').then(j) as Promise<{ granted: boolean }>,
    revokeCoderAgentEnv: () =>
      del('/api/ssh-agent/consent?grant=coder_agent_env').then(j) as Promise<{ granted: boolean }>,
    // Credential-redaction switch (Settings > Security > Credential redaction).
    // Two explicit verbs, not one helper that takes a method: the handler
    // applies the owner gate to the read and the write separately, and the
    // write is the ONLY writer of the keystone.
    credentialRedaction: () =>
      fetch('/api/security/credential-redaction').then(j) as Promise<CredentialRedactionState>,
    setCredentialRedaction: (enabled: boolean) =>
      put('/api/security/credential-redaction', { enabled }).then(j) as Promise<CredentialRedactionState>,
    // MCP safety switches (Settings > Security > Safety switches). Owner only on
    // both verbs; the PUT names one switch and is its only dashboard writer.
    safetySwitches: () =>
      fetch('/api/security/safety-switches').then(j) as Promise<SafetySwitchesState>,
    setSafetySwitch: (key: SafetySwitchKey, enabled: boolean) =>
      put('/api/security/safety-switches', { key, enabled }).then(j) as Promise<SafetySwitchesState>,
    /** The owner's per-folder choice for one tier: a folder agent's own hooks on
     *  KAS, or the folder's own Claude settings files. A yes covers only that tier.
     *  Owner only; the handler is the record's only dashboard writer. */
    setProjectHooksConsent: (
      folder: string,
      enabled: boolean,
      tier: 'kas' | 'claude' | 'harness' = 'kas',
      /** `prints`: the digests the card's row showed, so the yes covers only those bytes
       *  (the gateway refuses a mismatch, 409). A Claude Turn on names its
       *  ``{settings file: digest}`` entries, a harness Turn on its one
       *  ``{backend: configDigest}`` entry; `backend` says which backend the card is for
       *  (shape shared with the sibling Claude settings card). `chat`: the row's own
       *  chat, so that chat does not repeat the result as a row. `fingerprint`: the KAS
       *  row's hooks fingerprint, so a KAS Turn on saves nothing (409
       *  `project_hooks_consent_changed`) once the folder's hooks changed after the row. */
      opts: { prints?: Record<string, string>; backend?: string; chat?: string; fingerprint?: string } = {},
    ) =>
      put('/api/project-hooks/consent', {
        folder,
        enabled,
        tier,
        ...(opts.prints ? { prints: opts.prints } : {}),
        ...(opts.backend ? { backend: opts.backend } : {}),
        ...(opts.chat ? { chat: opts.chat } : {}),
        ...(opts.fingerprint ? { fingerprint: opts.fingerprint } : {}),
      }).then(j) as Promise<{ ok: boolean; enabled: boolean }>,
    /** One folder's current project-hooks state, read-only and owner only: the
     *  owner's Crew choice (`unset` when none) and whether the hooks run now. */
    /** `backend`: the harness card's backend. `files`: on the Claude card, the settings
     *  file names its row listed; the read-back then answers for those files only. */
    getProjectHooksConsent: (
      folder: string,
      tier?: 'kas' | 'claude' | 'harness',
      backend?: string,
      files?: string[],
    ) =>
      get(
        `/api/project-hooks/consent?folder=${encodeURIComponent(folder)}` +
          (tier ? `&tier=${tier}` : '') +
          (backend ? `&backend=${encodeURIComponent(backend)}` : '') +
          (tier === 'claude' && files && files.length ? `&files=${encodeURIComponent(files.join(','))}` : ''),
      ).then(j) as Promise<{
        state: 'on' | 'off' | 'unset'
        enabled: boolean
        /** Turned on, but a hook file could not be read: the folder's tool calls are refused. */
        blocked?: boolean
        /** The block is Kiro Crew's own record of choices: no click can save, so the card offers none. */
        record_blocked?: boolean
      }>,
    /** Reveal one removed credential to the owner. The value lives only in
     *  gateway memory; a 410 means it is gone (restart or expiry). The caller
     *  keeps the answer in memory only: never in storage or a query cache. */
    revealRedactedValue: (slot: string, id: string) =>
      post('/api/security/redacted-value', { slot, id }).then(j) as Promise<{ value: string }>,

    // Settings files edited outside the dashboard (Settings > Security). Owner
    // only. Both writes echo the reviewed `signature` and answer with the
    // refreshed snapshot; a 409 `pending_changed` means the file moved since.
    configPending: () =>
      get('/api/security/config-pending').then(jConfigPending) as Promise<ConfigPendingData>,
    applyConfigPending: (leaf: string, signature: string) =>
      post('/api/security/config-pending/' + encodeURIComponent(leaf) + '/apply', { signature }).then(j) as Promise<ConfigPendingData>,
    discardConfigPending: (leaf: string, signature: string) =>
      post('/api/security/config-pending/' + encodeURIComponent(leaf) + '/discard', { signature }).then(j) as Promise<ConfigPendingData>,

    // Bots missing from the settings (Settings > Security). Owner only. The read's
    // refusal is the same benign one as config-pending's. A 409 `settings_changed`
    // means the settings moved since `over`, and nothing was put back.
    botsMissing: () =>
      get('/api/security/bots-missing').then(jConfigPending) as Promise<BotsMissingData>,
    putBackBots: (at: string, over: string) =>
      post('/api/security/bots-missing/put-back', { at, over }).then(j) as Promise<BotsMissingData>,
    undoPutBackBots: (at: string) =>
      post('/api/security/bots-missing/undo', { at }).then(j) as Promise<BotsMissingData>,
    keepBotsMissing: (at: string) =>
      post('/api/security/bots-missing/keep', { at }).then(j) as Promise<BotsMissingData>,

    // MCP message-body fields (Settings > Security > Message body fields). Owner
    // gated; the add takes only a field the gate itself refused for size.
    mcpBodyFields: () =>
      get('/api/security/mcp-body-fields').then(j) as Promise<McpBodyFieldsData>,
    allowMcpBodyField: (row: McpBodyFieldRow) =>
      post('/api/security/mcp-body-fields', row).then(j) as Promise<McpBodyFieldsData>,
    removeMcpBodyField: (row: McpBodyFieldRow) =>
      del(
        '/api/security/mcp-body-fields?server=' + encodeURIComponent(row.server)
        + '&tool=' + encodeURIComponent(row.tool) + '&field=' + encodeURIComponent(row.field),
      ).then(j) as Promise<McpBodyFieldsData>,
  }

  return { posture, policies, secrets, consents }
}
