import monitorContract from './contract.json'
import { registerModuleStateReset } from '../lib/moduleStateReset'

export const STRUCTURED_MONITOR_LIMITS = monitorContract.limits

export const STRUCTURED_MONITOR_DEFAULTS = {
  cadenceSecs: STRUCTURED_MONITOR_LIMITS.cadenceSecs.defaultValue,
  maxRuntimeSecs: STRUCTURED_MONITOR_LIMITS.maxRuntimeSecs.defaultValue,
  maxAgentTurns: STRUCTURED_MONITOR_LIMITS.maxAgentTurns.defaultValue,
  maxTokens: STRUCTURED_MONITOR_LIMITS.maxTokens.defaultValue,
  maxProviderErrors: STRUCTURED_MONITOR_LIMITS.maxProviderErrors.defaultValue,
} as const

export type PullRequestMonitorKind =
  | 'azure_devops_pull_request'
  | 'bitbucket_pull_request'
  | 'github_pull_request'
  | 'gitlab_merge_request'

export const PULL_REQUEST_MONITOR_KINDS = (
  monitorContract.pullRequestMonitorKinds as PullRequestMonitorKind[]
)

/* The monitor kind vocabulary the dashboard treats as a known, actionable
 * structured monitor. The checked-in `contract.json` lists only the built-in
 * pull-request kinds; an edition can contribute its own kind at boot
 * (`register_monitor_kind`), and the backend probes it, but a kind
 * absent here fails the `supported` gate below and renders as "blocked" with
 * its save and restart controls disabled.
 *
 * `useMonitorContract` fetches the gateway's runtime kind list once and installs
 * it through `setRuntimeMonitorContract`, so a contributed kind reads as its
 * real state. The default is the bundled list, and a gateway without the
 * endpoint (404), an error, or a payload without the list all leave the bundled
 * vocabulary in force -- behaviour is unchanged with no contributed kinds. */
const BUNDLED_MONITOR_KINDS: ReadonlySet<string> = new Set(
  monitorContract.pullRequestMonitorKinds,
)
let runtimeMonitorKinds: ReadonlySet<string> | null = null

/** The runtime slice of the contract the dashboard can override at runtime. */
export interface RuntimeMonitorContract {
  pullRequestMonitorKinds?: readonly string[]
}

/** Install the gateway's runtime monitor contract, returning whether the kind
 * set actually changed (so a caller can repaint only when it did).
 *
 * The installed set is BUNDLED ∪ runtime: a gateway payload can only ADD kinds,
 * never shrink the built-in vocabulary, so a payload that omits a built-in (an
 * older or partial list) never makes a built-in kind read as blocked. A payload
 * without a non-empty `pullRequestMonitorKinds` array is a no-op and leaves the
 * bundled kinds in force. */
export function setRuntimeMonitorContract(contract: RuntimeMonitorContract): boolean {
  const kinds = contract.pullRequestMonitorKinds
  if (!Array.isArray(kinds) || !kinds.length
    || !kinds.every(kind => typeof kind === 'string')) {
    return false
  }
  const merged = new Set<string>(BUNDLED_MONITOR_KINDS)
  for (const kind of kinds) merged.add(kind)
  const current = activeMonitorKinds()
  const changed = merged.size !== current.size
    || [...merged].some(kind => !current.has(kind))
  runtimeMonitorKinds = merged
  return changed
}

/** Drop any runtime override, falling back to the bundled contract. */
export function resetRuntimeMonitorContract(): void {
  runtimeMonitorKinds = null
}
registerModuleStateReset(resetRuntimeMonitorContract)

/** The kind vocabulary in force: the runtime list when one was installed, else
 * the bundled list. */
export function activeMonitorKinds(): ReadonlySet<string> {
  return runtimeMonitorKinds ?? BUNDLED_MONITOR_KINDS
}

/** Whether a structured monitor kind is known (built-in or contributed). */
export function isKnownMonitorKind(kind: unknown): kind is string {
  return typeof kind === 'string' && activeMonitorKinds().has(kind)
}

/** Whether a kind is one of the built-in pull-request kinds (as opposed to a
 * kind an edition contributed at boot). Only the built-ins have a client-side
 * target parser (`normalizePullRequestMonitorTarget`); a contributed kind's
 * target is validated by its own parser on the backend, so the client must not
 * run the built-in parser against it. */
export function isBuiltInPullRequestMonitorKind(kind: unknown): kind is PullRequestMonitorKind {
  return typeof kind === 'string' && BUNDLED_MONITOR_KINDS.has(kind)
}

export type NormalizedPullRequestMonitorTarget = {
  kind: PullRequestMonitorKind
  target: string
}

export function normalizePullRequestMonitorTarget(
  target: string,
): NormalizedPullRequestMonitorTarget | null {
  let url: URL
  try {
    url = new URL(target)
  } catch {
    return null
  }
  if (url.protocol !== 'https:' || url.username || url.password) return null
  const parts = url.pathname.split('/').filter(Boolean)
  const canonical = (kind: PullRequestMonitorKind, canonicalParts: string[]) => ({
    kind,
    target: `${url.origin}/${canonicalParts.join('/')}`,
  })
  const githubParts = parts.at(-1) === 'files' ? parts.slice(0, -1) : parts
  if (!url.port && ['github.com', 'www.github.com'].includes(url.hostname)
    && githubParts.length === 4 && githubParts[2] === 'pull'
    && /^[1-9]\d*$/.test(githubParts[3])) {
    return canonical('github_pull_request', githubParts)
  }
  const gitlabParts = parts.at(-1) === 'diffs' ? parts.slice(0, -1) : parts
  if (gitlabParts.length >= 5 && gitlabParts.at(-3) === '-'
    && gitlabParts.at(-2) === 'merge_requests'
    && /^[1-9]\d*$/.test(gitlabParts.at(-1) ?? '')) {
    return canonical('gitlab_merge_request', gitlabParts)
  }
  if (url.hostname === 'dev.azure.com' && parts.length === 6 && parts[2] === '_git'
    && !url.port && parts[4] === 'pullrequest' && /^[1-9]\d*$/.test(parts[5])) {
    return canonical('azure_devops_pull_request', parts)
  }
  const bitbucketParts = parts.at(-1) === 'diff' ? parts.slice(0, -1) : parts
  if (url.hostname === 'bitbucket.org' && !url.port && bitbucketParts.length === 4
    && bitbucketParts[2] === 'pull-requests' && /^[1-9]\d*$/.test(bitbucketParts[3])) {
    return canonical('bitbucket_pull_request', bitbucketParts)
  }
  return null
}

export type MonitorStatus =
  | 'arm_pending'
  | 'active'
  | 'backing_off'
  | 'action_running'
  | 'success'
  | 'blocked'
  | 'budget_stopped'
  | 'user_stopped'

export const MONITOR_STATUS_KEYS: Record<MonitorStatus, string> = {
  action_running: 'components.sessionAutomationPopover.statuses.action_running',
  active: 'components.sessionAutomationPopover.statuses.active',
  arm_pending: 'components.sessionAutomationPopover.statuses.arm_pending',
  backing_off: 'components.sessionAutomationPopover.statuses.backing_off',
  blocked: 'components.sessionAutomationPopover.statuses.blocked',
  budget_stopped: 'components.sessionAutomationPopover.statuses.budget_stopped',
  success: 'components.sessionAutomationPopover.statuses.success',
  user_stopped: 'components.sessionAutomationPopover.statuses.user_stopped',
}

export interface LegacyGoalLoop {
  kind: 'legacy_goal_loop'
  id: string
  slotKey: string
  message: string
  /** Epoch seconds when the loop was armed; 0 when an older record omitted it. */
  createdAt?: number
  idleSecs: number
  maxCycles: number
  cycleCount: number
  active: boolean
  lastFireAt: number
  nextDueAt?: number
  maxRuntimeSecs?: number
  stoppedReason: string
  /** The agent's own words for an `agent_stop` (the REST row's and frame's
   *  `stopped_detail`). Present only when non-empty. */
  stoppedDetail?: string
  /** The settled outcome of the loop's own watch (`success` / `blocked`, '' while
   *  none), from the frame's `monitor_outcome`. The popover words a finished
   *  watch by it: merged, or closed without merging. */
  monitorOutcome: string
  /** The kind of subject that watch observed (`gh-pr`, `work-ledger`), from the
   *  frame's `monitor_kind`; '' with no watch. */
  monitorKind: string
  /** An active loop holding for an unanswered approval (the REST row's and
   *  frame's `approval_stalled`). Present only when true. */
  approvalStalled?: boolean
  /** An active work-ledger watch holding while every open item waits on a person
   *  (the REST row's and frame's `waiting_on_person`). Present only when true. */
  waitingOnPerson?: boolean
  /** That hold declared by the loop's own agent rather than read off the ledger
   *  (the REST row's and frame's `person_wait_declared`). Present only when true. */
  personWaitDeclared?: boolean
  /** How a declared person-wait was released (the REST row's and frame's
   *  `person_wait_release`): `expired` when the clock lifted it with no reply,
   *  `person`/`agent` when one of them acted. Present only when a non-empty string. */
  personWaitRelease?: string
  /** While a declared hold is on, when it expires in epoch seconds (the REST
   *  row's and frame's `person_wait_expires_at`): the earlier of 24h and the
   *  loop's remaining runtime budget. Present only while a hold is on (positive). */
  personWaitExpiresAt?: number
  /** The backend's authoritative answer for which bound supplied that expiry;
   *  required for correctness when host suspend separates the live monotonic
   *  runtime from persisted wall-clock timestamps. */
  personWaitEndsOnBudget?: boolean
  /** The kill-switch file the server substitutes for `{{STOP_FILE}}` at fire
   *  time; '' when the loop was armed with none. Carried by the REST reads
   *  (`asdict(loop)`), not by the websocket frame, which withholds paths -- so
   *  `undefined` means "not known here", while '' is a real "no sentinel".
   *  Kept only so the goal editor can say which of the two it is (#10458). */
  stopSentinelPath?: string
  /** The wake judge's brief and its last reading, in the wire's own spelling.
   *  This record is what the session popover renders a loop from, so a judge the
   *  REST read publishes reaches the owner only by being carried here: the
   *  popover's own loop shape is rebuilt from this one field by field, and a
   *  value absent here is indistinguishable to it from a plain timer. Both keep
   *  snake_case names because the same normalizer parses both the REST row
   *  and the popover's own edited loop back into this shape. */
  judge?: { wake_when?: string; quiet_when?: string; targets?: string[] }
  judge_last_verdict?: { outcome?: string; evidence_items?: number; at?: number }
}

/** One extra pull request a watch also wakes on (`also_wake_on`), with the
 *  record the backend keeps for it (`also_wake_state`). */
export interface AlsoWakeExtra {
  target: string
  /** `open`, `merged`, `closed` or `unreadable`. */
  state: string
  /** Epoch seconds the end state was seen; 0 while open. */
  at: number
  wakeClaimed: boolean
}

export interface StructuredMonitor {
  kind: 'structured_monitor'
  id: string
  slotKey: string
  active: boolean
  actionable: boolean
  version: number
  monitorKind: PullRequestMonitorKind | string
  objective: 'review_ready' | string
  target: string
  /** Epoch seconds when the monitor was armed; 0 when an older record omitted it. */
  createdAt?: number
  cadenceSecs: number
  nextProbeAt: number
  wakeInstructions: string
  budgets: {
    maxRuntimeSecs: number
    maxAgentTurns: number
    maxTokens: number
    maxProviderErrors: number
  }
  latest: {
    classification: string
    reasonCode: string
    observedAt: number
    decision: string
  }
  usage: {
    probes: number
    wakes: number
    agentTurns: number
    inputTokens: number
    outputTokens: number
    providerErrors: number
    tokenUsageKnown: boolean
  }
  action: {
    wakeInFlight: boolean
    wakeDelivery: string
  }
  terminal: null | {
    outcome: string
    reason: string
    stoppedAt: number
  }
  /** Present only when the watch lists extras, so a record without them keeps
   *  today's shape. */
  alsoWakeOn?: AlsoWakeExtra[]
}

export type AutomationRecord = LegacyGoalLoop | StructuredMonitor

type JsonObject = Record<string, unknown>

/** Remove the dashboard prefixes from a session key: one `dashboard:` (the live
 * transport form), then any stacked `dashboard_` (the persisted-file form, which
 * repeated normalization can stack). `deleteHistorySession` uses it to find a
 * deleted session's prompt stash. */
export function stripDashboardSessionPrefixes(key: string): string {
  let folded = key
  if (folded.startsWith('dashboard:')) folded = folded.slice('dashboard:'.length)
  while (folded.startsWith('dashboard_')) folded = folded.slice('dashboard_'.length)
  return folded
}

/** Match the backend's persisted dashboard-slot filename fold. Channel session
 * keys use transport punctuation (`slack:<ts>`) while dashboard slots use the
 * corresponding safe stem (`slack_<ts>`). */
export function dashboardAutomationSlotKey(key: string): string {
  return stripDashboardSessionPrefixes(key).replace(/[^a-zA-Z0-9_.-]/g, '_')
}

function object(value: unknown): JsonObject | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as JsonObject
    : null
}

function text(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function finite(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function count(value: unknown, fallback = 0): number {
  const n = finite(value, fallback)
  return Number.isInteger(n) && n >= 0 ? n : fallback
}

function positive(value: unknown, fallback: number): number {
  const n = finite(value, fallback)
  return Number.isInteger(n) && n > 0 ? n : fallback
}

// The reader for a budget whose 0 is a meaning rather than a missing value.
// `positive` would swap that 0 for the fallback, turning an explicit "no wake
// ceiling" into whatever the default happens to be.
function unlimitedOrPositive(value: unknown, fallback: number): number {
  const n = finite(value, fallback)
  return Number.isInteger(n) && n >= 0 ? n : fallback
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

// The floor comes from the contract's own `minimum`, not from positivity: one
// budget (`maxAgentTurns`) publishes a minimum of 0, where 0 means unlimited.
function isBoundedInteger(
  value: unknown,
  limits: { minimum: number; maximum: number },
): value is number {
  return isCount(value) && value >= limits.minimum && value <= limits.maximum
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isTimestamp(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
}

function isNullableEnum(value: unknown, values: readonly string[]): boolean {
  return value === null || (typeof value === 'string' && values.includes(value))
}

function owns(value: JsonObject, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(value, key)
}

/** The judge half of a loop row, coerced field by field like every other one.
 *
 * The popover renders the criterion as text and the verdict count as a number, so
 * a wire value of the wrong type reaches a `.trim()` or a plural rule that has no
 * answer for it. Coercing here keeps a malformed judge inert -- it reads as no
 * judge -- instead of throwing inside the render of a loop that is otherwise fine.
 * An absent key stays absent, because the reader's own rule is that a brief with
 * neither sentence is not a judge, and a synthesized empty one would say the
 * record carried something it did not. */
function judgeFields(loop: JsonObject): Partial<LegacyGoalLoop> {
  const fields: Partial<LegacyGoalLoop> = {}
  const brief = object(loop.judge)
  if (brief) {
    const targets = Array.isArray(brief.targets)
      ? brief.targets.filter((entry): entry is string => typeof entry === 'string')
      : []
    fields.judge = {
      wake_when: text(brief.wake_when),
      quiet_when: text(brief.quiet_when),
      targets,
    }
  }
  const verdict = object(loop.judge_last_verdict)
  if (verdict) {
    fields.judge_last_verdict = {
      outcome: text(verdict.outcome),
      evidence_items: count(verdict.evidence_items),
      at: finite(verdict.at),
    }
  }
  return fields
}

const ALSO_WAKE_STATES: ReadonlySet<string> = new Set(['open', 'merged', 'closed', 'unreadable'])

/** The extras a watch lists, in configured order. Display only, so a malformed
 * field reads as no extras and never joins the `supported` gate. */
function alsoWakeFields(monitor: JsonObject | null): Pick<StructuredMonitor, 'alsoWakeOn'> {
  const listed = Array.isArray(monitor?.also_wake_on) ? monitor.also_wake_on : []
  const records = object(monitor?.also_wake_state)
  const extras = listed
    .filter((target): target is string => typeof target === 'string' && !!target)
    .map((target): AlsoWakeExtra => {
      const record = records && owns(records, target) ? object(records[target]) : null
      const state = text(record?.state)
      return {
        target,
        state: ALSO_WAKE_STATES.has(state) ? state : 'open',
        at: finite(record?.at),
        wakeClaimed: record?.wake_claimed === true,
      }
    })
  return extras.length ? { alsoWakeOn: extras } : {}
}

/** The legacy compatibility feed also projects structured monitors, but
 * deliberately withholds both the prompt and structured payload. Only rows
 * carrying their own message are complete legacy records. */
export function isFullLegacyAutomationRecord(raw: unknown): boolean {
  const envelope = object(raw)
  if (!envelope) return false
  const loop = object(envelope.loop) ?? envelope
  return owns(loop, 'message')
}

function structuredFallback(
  loop: JsonObject,
  monitor: JsonObject | null,
  slotKey: string,
): StructuredMonitor {
  const budgets = object(monitor?.budgets)
  const outcome = text(monitor?.outcome)
  const active = loop.active === true && !outcome
  return {
    kind: 'structured_monitor',
    id: text(loop.id),
    slotKey,
    active,
    actionable: false,
    version: positive(monitor?.version, 1),
    monitorKind: text(monitor?.kind, 'unknown'),
    objective: text(monitor?.objective, 'unknown'),
    target: text(monitor?.target),
    createdAt: finite(monitor?.created_ts),
    cadenceSecs: positive(monitor?.cadence_secs, STRUCTURED_MONITOR_DEFAULTS.cadenceSecs),
    nextProbeAt: finite(monitor?.next_probe_at),
    wakeInstructions: text(monitor?.wake_instructions),
    budgets: {
      maxRuntimeSecs: positive(budgets?.max_runtime_secs, STRUCTURED_MONITOR_DEFAULTS.maxRuntimeSecs),
      maxAgentTurns: unlimitedOrPositive(budgets?.max_agent_turns, STRUCTURED_MONITOR_DEFAULTS.maxAgentTurns),
      maxTokens: positive(budgets?.max_tokens, STRUCTURED_MONITOR_DEFAULTS.maxTokens),
      maxProviderErrors: positive(budgets?.max_provider_errors, STRUCTURED_MONITOR_DEFAULTS.maxProviderErrors),
    },
    latest: {
      classification: text(monitor?.last_observation_status),
      reasonCode: text(monitor?.last_observation_reason_code),
      observedAt: finite(monitor?.last_observed_at),
      decision: text(monitor?.last_decision),
    },
    usage: {
      probes: count(monitor?.probe_count),
      wakes: count(monitor?.wake_count),
      agentTurns: count(monitor?.agent_turns),
      inputTokens: count(monitor?.input_tokens),
      outputTokens: count(monitor?.output_tokens),
      providerErrors: count(monitor?.provider_error_count),
      tokenUsageKnown: monitor?.token_usage_known === true,
    },
    action: {
      wakeInFlight: monitor?.wake_in_flight === true,
      wakeDelivery: text(monitor?.wake_delivery),
    },
    terminal: outcome ? {
      outcome,
      reason: text(monitor?.stopped_reason, text(loop.stopped_reason)),
      stoppedAt: finite(monitor?.stopped_at),
    } : null,
    ...alsoWakeFields(monitor),
  }
}

/**
 * Normalize either a REST loop record or an `autonudge_state` WS envelope.
 * A structured marker is never downgraded to legacy when its payload is
 * malformed or from a newer schema: it remains inspectable and inert.
 */
export function normalizeAutomationRecord(raw: unknown): AutomationRecord | null {
  const envelope = object(raw)
  if (!envelope) return null
  const loop = object(envelope.loop) ?? envelope
  const removed = object(envelope.loop) !== null && envelope.event === 'removed'
  if (removed && owns(loop, 'monitor')) return null
  const id = text(loop.id)
  const slotKey = dashboardAutomationSlotKey(text(loop.slot_key, text(envelope.slot)))
  if (!id || !slotKey) return null

  /* A GATED prompt loop is a goal loop with a watch, never a bounded monitor:
     the `autonudge_state` frame withholds its `monitor` record and carries the
     two scalars the Done wording needs, but the REST row (`GET /api/autonudge`,
     the cold seed and the popover's cold read) ships the nested record and no
     scalars. Read by `monitor` alone, that row was a structured monitor the
     seed then dropped, so a finished goal reloaded as no goal at all. */
  const gatedRecord = loop.gate === true ? object(loop.monitor) : null
  if (!owns(loop, 'monitor') || loop.gate === true) {
    return {
      kind: 'legacy_goal_loop',
      id,
      slotKey,
      message: text(loop.message),
      createdAt: finite(loop.created_ts),
      idleSecs: count(loop.idle_secs),
      maxCycles: count(loop.max_cycles),
      cycleCount: count(loop.cycle_count),
      active: !removed && loop.active === true,
      lastFireAt: finite(loop.last_fire_ts),
      nextDueAt: finite(loop.next_due_ts),
      maxRuntimeSecs: count(loop.max_runtime_secs),
      stoppedReason: text(loop.stopped_reason),
      ...(text(loop.stopped_detail) ? { stoppedDetail: text(loop.stopped_detail) } : {}),
      monitorOutcome: text(loop.monitor_outcome, text(gatedRecord?.outcome)),
      monitorKind: text(loop.monitor_kind, text(gatedRecord?.kind)),
      ...(loop.approval_stalled === true ? { approvalStalled: true } : {}),
      ...(loop.waiting_on_person === true ? { waitingOnPerson: true } : {}),
      ...(loop.person_wait_declared === true ? { personWaitDeclared: true } : {}),
      ...(typeof loop.person_wait_release === 'string' && loop.person_wait_release !== ''
        ? { personWaitRelease: loop.person_wait_release }
        : {}),
      ...(typeof loop.person_wait_expires_at === 'number'
        && Number.isFinite(loop.person_wait_expires_at)
        && loop.person_wait_expires_at > 0
        ? { personWaitExpiresAt: loop.person_wait_expires_at }
        : {}),
      ...(typeof loop.person_wait_ends_on_budget === 'boolean'
        ? { personWaitEndsOnBudget: loop.person_wait_ends_on_budget }
        : {}),
      ...(typeof loop.stop_sentinel_path === 'string'
        ? { stopSentinelPath: loop.stop_sentinel_path }
        : {}),
      ...judgeFields(loop),
    }
  }

  const monitor = object(loop.monitor)
  const budgets = object(monitor?.budgets)
  const version = positive(monitor?.version, 1)
  const requiredCountsValid = [
    monitor?.wake_count,
    monitor?.agent_turns,
    monitor?.input_tokens,
    monitor?.output_tokens,
    monitor?.probe_count,
    monitor?.provider_error_count,
    monitor?.consecutive_provider_errors,
  ].every(isCount)
  const requiredLimitsValid = !!budgets
    && isBoundedInteger(monitor?.cadence_secs, STRUCTURED_MONITOR_LIMITS.cadenceSecs)
    && isBoundedInteger(budgets.max_runtime_secs, STRUCTURED_MONITOR_LIMITS.maxRuntimeSecs)
    && isBoundedInteger(budgets.max_agent_turns, STRUCTURED_MONITOR_LIMITS.maxAgentTurns)
    && isBoundedInteger(budgets.max_tokens, STRUCTURED_MONITOR_LIMITS.maxTokens)
    && isBoundedInteger(
      budgets.max_provider_errors,
      STRUCTURED_MONITOR_LIMITS.maxProviderErrors,
    )
  const requiredTimestampsValid = [
    loop.last_fire_ts,
    loop.next_due_ts,
    monitor?.last_observed_at,
    monitor?.completion_evidence_deadline,
    monitor?.last_completed_at,
    monitor?.last_probe_at,
    monitor?.next_probe_at,
    monitor?.stopped_at,
  ].every(isTimestamp)
  const requiredStringsValid = [
    loop.stopped_reason,
    monitor?.last_fingerprint,
    monitor?.last_wake_fingerprint,
    monitor?.last_completion_fingerprint,
    monitor?.last_observation_reason_code,
    monitor?.stopped_reason,
  ].every(value => typeof value === 'string')
  const enumsValid = isNullableEnum(
    monitor?.wake_delivery,
    monitorContract.enums.wakeDelivery,
  ) && isNullableEnum(
    monitor?.last_completion_disposition,
    monitorContract.enums.lastCompletionDisposition,
  ) && isNullableEnum(
    monitor?.last_decision,
    monitorContract.enums.lastDecision,
  ) && isNullableEnum(
    monitor?.last_provider_error,
    monitorContract.enums.lastProviderError,
  ) && isNullableEnum(
    monitor?.last_observation_status,
    monitorContract.enums.lastObservationStatus,
  ) && isNullableEnum(monitor?.outcome, monitorContract.enums.outcome)
  const outcome = typeof monitor?.outcome === 'string' ? monitor.outcome : null
  const active = !removed && loop.active === true
  const lifecycleValid = typeof loop.active === 'boolean' && active !== (outcome !== null)
  const supported = !!monitor
    && monitor.version === monitorContract.monitorStateVersion
    && isKnownMonitorKind(monitor.kind)
    && text(monitor.objective) === 'review_ready'
    && !!text(monitor.target)
    && !!budgets
    && requiredLimitsValid
    && requiredCountsValid
    && requiredTimestampsValid
    && requiredStringsValid
    && isPositiveInteger(monitor.config_generation)
    && enumsValid
    && typeof monitor.wake_in_flight === 'boolean'
    && typeof monitor.token_usage_known === 'boolean'
    && typeof monitor.wake_instructions === 'string'
    && monitor.wake_instructions.length
      <= STRUCTURED_MONITOR_LIMITS.wakeInstructions.maximumLength
    && lifecycleValid
  if (!supported) return structuredFallback(loop, monitor, slotKey)

  return {
    kind: 'structured_monitor',
    id,
    slotKey,
    active,
    actionable: monitor.stopped_reason !== 'invalid_monitor_record'
      && outcome !== 'session_close',
    version,
    monitorKind: text(monitor.kind),
    objective: text(monitor.objective),
    target: text(monitor.target),
    createdAt: finite(monitor.created_ts),
    cadenceSecs: positive(monitor.cadence_secs, STRUCTURED_MONITOR_DEFAULTS.cadenceSecs),
    nextProbeAt: finite(monitor.next_probe_at) || finite(loop.next_due_ts),
    wakeInstructions: text(monitor.wake_instructions),
    budgets: {
      maxRuntimeSecs: positive(budgets.max_runtime_secs, STRUCTURED_MONITOR_DEFAULTS.maxRuntimeSecs),
      maxAgentTurns: unlimitedOrPositive(budgets.max_agent_turns, STRUCTURED_MONITOR_DEFAULTS.maxAgentTurns),
      maxTokens: positive(budgets.max_tokens, STRUCTURED_MONITOR_DEFAULTS.maxTokens),
      maxProviderErrors: positive(budgets.max_provider_errors, STRUCTURED_MONITOR_DEFAULTS.maxProviderErrors),
    },
    latest: {
      classification: text(monitor.last_observation_status),
      reasonCode: text(monitor.last_observation_reason_code),
      observedAt: finite(monitor.last_observed_at),
      decision: text(monitor.last_decision),
    },
    usage: {
      probes: count(monitor.probe_count),
      wakes: count(monitor.wake_count),
      agentTurns: count(monitor.agent_turns),
      inputTokens: count(monitor.input_tokens),
      outputTokens: count(monitor.output_tokens),
      providerErrors: count(monitor.provider_error_count),
      tokenUsageKnown: monitor.token_usage_known === true,
    },
    action: {
      wakeInFlight: monitor.wake_in_flight === true,
      wakeDelivery: text(monitor.wake_delivery),
    },
    terminal: outcome ? {
      outcome,
      reason: text(monitor.stopped_reason, text(loop.stopped_reason)),
      stoppedAt: finite(monitor.stopped_at),
    } : null,
    ...alsoWakeFields(monitor),
  }
}

export function isAutomationRunning(record: AutomationRecord | null | undefined): boolean {
  if (!record) return false
  return record.kind === 'legacy_goal_loop'
    ? record.active
    : record.active && record.terminal === null
}

/** A proven active watch suitable for the avatar and Profile readout.
 * Close safety is broader: an active future-schema record must still block
 * close even though this build cannot truthfully animate or describe it. */
export function isAutomationActive(record: AutomationRecord | null | undefined): boolean {
  return isAutomationRunning(record)
    && (record?.kind === 'legacy_goal_loop' || record?.actionable === true)
}

export function deriveAutomationStatus(record: AutomationRecord): MonitorStatus {
  if (record.kind === 'legacy_goal_loop') return record.active ? 'active' : 'user_stopped'
  if (!record.actionable) return 'blocked'
  if (record.terminal) {
    if (record.terminal.outcome === 'success') return 'success'
    if (record.terminal.outcome === 'budget') return 'budget_stopped'
    if (record.terminal.outcome === 'user_stop') return 'user_stopped'
    return 'blocked'
  }
  if (!record.active) return 'blocked'
  if (record.action.wakeInFlight && record.action.wakeDelivery === 'dispatched') {
    return 'action_running'
  }
  if (record.latest.decision === 'retry_provider'
    || (record.action.wakeInFlight && record.action.wakeDelivery === 'busy')) {
    return 'backing_off'
  }
  return record.usage.probes === 0 ? 'arm_pending' : 'active'
}

/** Read a slot-indexed collection without walking Object.prototype. */
export function automationForSlot(
  automations: Record<string, AutomationRecord> | undefined,
  slotKey: string,
): AutomationRecord | null {
  if (!automations || !Object.prototype.hasOwnProperty.call(automations, slotKey)) return null
  return automations[slotKey] ?? null
}
