/**
 * Which error rows are which: the row kinds the backend stamps, the readers of
 * their fields, and the session-start streak. Kept apart from the card
 * (`ErrorCard`), so the transcript can sort its rows without loading the card,
 * which loads with the first error row a chat draws (`lazyErrorCard.tsx`).
 */
import type { ChatMessage } from '../../types'
import type { OpenMateSessionsState } from '../../lib/crewMode'
import { settingsPath } from '../../components/settingsPath'
import { AGENT_HARNESS_SETTINGS_TAB } from '../developer/kiroSignInLink'
import { fmtDateTime } from '../../i18n/format'
import { isStopEvent } from '../../lib/stopEvent'
import { isGatewaySubagentCard } from '../../lib/subagentCompletion'
import { isSystemNoticeKind } from '../../lib/systemNotice'
import { injectOpensTurn } from './RecoveryCard'
import { resumeProseFor } from './gatewayNotice'

/** Where a capability refusal's fix lives: the member's Approvals section in
 *  the crewmate editor, or the editor itself (its Built from field picks the
 *  agent), the bot's own harness setting (`profile`), or Settings → Agent
 *  Harness for a chat that is not a bot's (`harness`). */
export type CapabilityFix = 'capabilities' | 'member' | 'profile' | 'harness'

/** Session-start refusals the backend stamps (`meta.code`) from
 *  `agent_capabilities.prepare_member_capabilities`
 *  (`chat_runner._SESSION_START_REFUSAL_TEXT`). A retry re-runs the same check, so each row
 *  shows its own copy and fix instead of Resume. No `fix`: the fix is outside
 *  the dashboard, and the copy names it. */
export const CAPABILITY_REFUSAL_COPY = {
  materialization_changed: 'pages.chat.errorCard.capabilities_changed',
  parent_identity_changed: 'pages.chat.errorCard.capabilities_parent_changed',
  foreign_private_copy: 'pages.chat.errorCard.capabilities_foreign_copy',
  project_identity_changed: 'pages.chat.errorCard.capabilities_project_changed',
  private_template_shadowed: 'pages.chat.errorCard.capabilities_template_shadowed',
}
type CapabilityRefusalCode = keyof typeof CAPABILITY_REFUSAL_COPY
const CAPABILITY_REFUSAL_FIX: Readonly<Record<CapabilityRefusalCode, CapabilityFix | undefined>> = {
  materialization_changed: 'capabilities',
  // No dashboard surface detaches a member from its parent, so the in-app fix
  // is the editor's Built from field (or putting the parent back, as the copy says).
  parent_identity_changed: 'member',
  foreign_private_copy: 'member',
  project_identity_changed: undefined,
  private_template_shadowed: undefined,
}

/** Where a capability fix opens `member`: the bot's Agent harness setting on
 *  its Profile tab's Settings page (`profile`), Settings → Agent Harness, which
 *  names no member (`harness`), else the member in the crewmate editor, on its
 *  Approvals section for `capabilities`. */
export function memberCapabilitiesLink(member: string, fix: CapabilityFix): { to: string; state?: OpenMateSessionsState } {
  if (fix === 'harness') return { to: settingsPath({ tab: AGENT_HARNESS_SETTINGS_TAB }) }
  if (fix === 'profile') {
    return { to: `/members?member=${encodeURIComponent(member)}`, state: { openMateSessions: true, tab: 'profile', setting: 'acp_backend' } }
  }
  const pane = fix === 'capabilities' ? '&pane=capabilities' : ''
  return { to: `/capabilities?tab=crews&crew=${encodeURIComponent(member)}${pane}` }
}

export const capabilityRefusal = (m: Pick<ChatMessage, 'meta'>): { code: CapabilityRefusalCode; fix?: CapabilityFix } | undefined => {
  const code = (m.meta as { code?: unknown } | undefined)?.code
  if (typeof code !== 'string' || !Object.hasOwn(CAPABILITY_REFUSAL_COPY, code)) return undefined
  const known = code as CapabilityRefusalCode
  return { code: known, fix: CAPABILITY_REFUSAL_FIX[known] }
}

/** Row kind the backend stamps on a terminal model-entitlement rejection
 *  (`chat_utils.MODEL_UNENTITLED_KIND`). Both carriers are load-bearing for the
 *  same reason as `isRetryNotice`: the live broadcast ships `kind`, a rebuilt
 *  transcript `meta.kind`. */
const MODEL_UNENTITLED_KIND = 'model_unentitled'

export const isModelUnentitled = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === MODEL_UNENTITLED_KIND || (m.meta as { kind?: string } | undefined)?.kind === MODEL_UNENTITLED_KIND

/** Row kind the backend stamps on the terminal error an `AcpAuthRequired` turn
 *  produces (`chat_utils.AUTH_REQUIRED_KIND`): the agent process reported it is
 *  not signed in. Same two carriers as above. */
const AUTH_REQUIRED_KIND = 'auth_required'

export const isAuthRequired = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === AUTH_REQUIRED_KIND || (m.meta as { kind?: string } | undefined)?.kind === AUTH_REQUIRED_KIND

/** Row kind for the same signed-out turn on the Kiro CLI harness, which runs on
 *  kiro-cli's own sign-in (`chat_utils_injected_rows.KIRO_CLI_SIGN_IN_KIND`): the row shows
 *  kiro-cli's two sign-in commands instead of Crew's card. Same two carriers. */
const KIRO_CLI_SIGN_IN_KIND = 'kiro_cli_sign_in'

export const isKiroCliSignIn = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === KIRO_CLI_SIGN_IN_KIND || (m.meta as { kind?: string } | undefined)?.kind === KIRO_CLI_SIGN_IN_KIND

/** That row from kiro-cli's relay, which runs on either sign-in (`meta.crew_sign_in`). */
export const kiroCliRowOffersCrewSignIn = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  isKiroCliSignIn(m) && (m.meta as { crew_sign_in?: unknown } | undefined)?.crew_sign_in === true

/** Row kind the backend stamps on the terminal error a SPENT PLAN ALLOWANCE
 *  produces (`chat_utils.USAGE_LIMIT_KIND`): the provider refused the turn
 *  because the account's usage limit is reached. Decided from the raw frame on
 *  the backend, never from the prose here -- a copy edit or a translation moves
 *  the words, not the kind. Same two carriers as above. */
const USAGE_LIMIT_KIND = 'usage_limit'

export const isUsageLimit = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === USAGE_LIMIT_KIND || (m.meta as { kind?: string } | undefined)?.kind === USAGE_LIMIT_KIND

/** When a `usage_limit` row's limit opens again, as epoch milliseconds. The backend
 *  stamps `meta.reset_at` (an ISO instant) only when it read the provider's reset
 *  clause; absent or unparseable, there is nothing to show. The one reader of it. */
export const limitResetAt = (meta: ChatMessage['meta']): number | undefined => {
  if (!isUsageLimit({ meta })) return undefined
  const raw = (meta as { reset_at?: unknown } | undefined)?.reset_at
  const at = typeof raw === 'string' ? Date.parse(raw) : NaN
  return Number.isFinite(at) ? at : undefined
}

/** That instant in the reader's locale and time zone. */
export const limitResetTime = (meta: ChatMessage['meta']): string | undefined => {
  const at = limitResetAt(meta)
  return at === undefined ? undefined : fmtDateTime(at)
}

/** The row's own `reset_at` string, when `limitResetAt` reads it: the card sends it
 *  back unchanged, since a `Date` keeps only milliseconds of it. */
export const limitResetIso = (meta: ChatMessage['meta']): string | undefined =>
  limitResetAt(meta) === undefined ? undefined : String((meta as { reset_at?: unknown }).reset_at)


/** Row kind the backend stamps on the terminal error a SESSION START that never
 *  answered produces (`chat_utils.SESSION_START_FAILED_KIND`): `session/new`
 *  timed out, so the turn has no agent session at all. Decided from the
 *  exception's tag on the backend, never from the prose here -- the timeout
 *  message carries a diagnostic suffix that changes, and a translation moves
 *  the words. Same two carriers as above. */
const SESSION_START_FAILED_KIND = 'session_start_failed'

export const isSessionStartFailed = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === SESSION_START_FAILED_KIND || (m.meta as { kind?: string } | undefined)?.kind === SESSION_START_FAILED_KIND

/** Row kind the backend stamps on the error row a turn that hit its time limit
 *  leaves (`turn_dispatch.TURN_TIMEOUT_KIND`). The limit is a setting, so the
 *  row links to it beside Resume. Same two carriers as above. */
const TURN_TIMEOUT_KIND = 'turn_timeout'

export const isTurnTimeout = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === TURN_TIMEOUT_KIND || (m.meta as { kind?: string } | undefined)?.kind === TURN_TIMEOUT_KIND

/** Row kind the backend stamps on the terminal error a CONTEXT OVERFLOW
 *  produces (`chat_utils.CONTEXT_OVERFLOW_KIND`): the conversation does
 *  not fit in one request ("Input is too long"). A retry, a Resume or another
 *  model re-sends the same history, so the row offers a fresh session instead.
 *  Same two carriers as above. */
const CONTEXT_OVERFLOW_KIND = 'context_overflow'

export const isContextOverflow = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === CONTEXT_OVERFLOW_KIND || (m.meta as { kind?: string } | undefined)?.kind === CONTEXT_OVERFLOW_KIND

/** Where the fresh-session press on a `context_overflow` row stands. */
export type FreshSessionState = 'idle' | 'pending' | 'done'

/** Row kind the backend stamps on the terminal error the provider's MANY-IMAGE
 *  PIXEL cap produces (`chat_utils.IMAGE_REPAIR_KIND`): an image already in the
 *  native history is larger than 2000px, so once the conversation holds many
 *  images one oversized image rejects the whole turn. A retry or Resume re-sends
 *  the same history. Unlike a context overflow this is recoverable WITHOUT
 *  losing turns, so the row offers "Repair images and resume" -- downscale the
 *  oversized images in place, then re-issue the turn. Same two carriers as
 *  above. */
const IMAGE_REPAIR_KIND = 'image_repair'

export const isImageRepair = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === IMAGE_REPAIR_KIND || (m.meta as { kind?: string } | undefined)?.kind === IMAGE_REPAIR_KIND

/** Where the repair-images press on an `image_repair` row stands. `pending`
 *  while the repair + re-issue runs, `done` once the turn was re-issued,
 *  `done_not_resumed` when the images were repaired but the turn did not restart
 *  (a turn raced) — the card then keeps a Resume affordance — and `failed` when
 *  the repair itself was refused (a 409, e.g. a prior backup sidecar is already
 *  there): the card drops the Repair button, which would only fail again, and
 *  the shared refused-press notice carries the reason. `failed_not_persistent`
 *  is the same dead end for an Incognito / Temporary chat, whose reload would
 *  erase its history, so the card names that reason instead. */
export type RepairImagesState = 'idle' | 'pending' | 'done' | 'done_not_resumed' | 'failed' | 'failed_not_persistent'

/** Row kind the backend stamps on a refused app-owned agent turn
 *  (`chat_utils.APP_AGENT_REFUSED_KIND`): the app's agent is shadowed,
 *  ambiguous or not installed. A retry re-runs the same check, so the row
 *  offers no Resume. Same two carriers as above. */
const APP_AGENT_REFUSED_KIND = 'app_agent_refused'

export const isAppAgentRefused = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === APP_AGENT_REFUSED_KIND || (m.meta as { kind?: string } | undefined)?.kind === APP_AGENT_REFUSED_KIND

/** Row kind the backend stamps on the terminal error a session start leaves
 *  when kiro-cli is not installed (`chat_utils.KIRO_CLI_MISSING_KIND`).
 *  The prose names the install fix. A feature-request chat offers the
 *  repository's form on this row, since that action is an agent turn and no
 *  agent can start. Same two carriers as above. */
const KIRO_CLI_MISSING_KIND = 'kiro_cli_missing'

export const isKiroCliMissing = (m: Pick<ChatMessage, 'kind' | 'meta'>): boolean =>
  m.kind === KIRO_CLI_MISSING_KIND || (m.meta as { kind?: string } | undefined)?.kind === KIRO_CLI_MISSING_KIND

/** Row kinds the backend stamps on a session-start notice, with the catalog key
 *  the card shows instead of the row's wire text (the channel fallback): a chat
 *  whose folder was an earlier run's scratch folder
 *  (`session_allocation_parts/get_or_create.py`). Rows of the removed Kiro Cloud
 *  Sessions (`cloud_session_replayed`, `cloud_session_replaced`) are not listed,
 *  so an old chat still shows them with their stored text. */
const START_NOTICE_KEYS: Record<string, string> = {
  hidden_scratch_cwd_skipped: 'pages.chat.errorCard.hidden_scratch_folder',
}

/** The catalog key of a session-start notice row, or `''`. */
export const startNoticeKey = (meta: ChatMessage['meta']): string => {
  const kind = (meta as { kind?: string } | undefined)?.kind
  return (kind && Object.hasOwn(START_NOTICE_KEYS, kind) && START_NOTICE_KEYS[kind]) || ''
}

/** Consecutive tagged session-start failures at which the card stops offering
 *  Resume and the server refuses the re-run (`session_start_repeat`). Two, not
 *  one: a single timed-out start is host weather and the first Resume is the
 *  retry it deserves; the second identical failure is the signal that nothing
 *  a retry can change is wrong. Mirrors `_SESSION_START_REPEAT_REFUSAL_AT` in
 *  `src/kiro_crew/dashboard/chat_handlers.py`. */
export const SESSION_START_REPEAT_REFUSAL_AT = 2

/**
 * How many session starts in a row failed at the tail of the transcript.
 *
 * Mirrors `session_start_failure_streak` in
 * `src/kiro_crew/dashboard/chat_api/continue_turn.py` -- the two must agree, or the card
 * hides a Resume the server would honour (or offers one it refuses). Walks back
 * from the newest row counting `error` rows of the `session_start_failed` kind.
 * Rows that are not the conversation's floor are walked past -- tool rows,
 * notices, and the `recovery` inject a Resume press lands as, which resumes the
 * SAME turn and is what makes two Resume-separated failures consecutive. The
 * walk stops at the first row that IS new information: a user or assistant row
 * with content (a typed retry is a new attempt and starts the count over), a
 * Stop card, an error row of any OTHER kind (a connection-lost row is a
 * different failure, not a third start), or a row that OPENS a turn of its own
 * -- a nudge, a sub-agent completion, or an `inject` that `injectOpensTurn`
 * classifies as new work -- since a failure before such a row belongs to a
 * different turn and must not cost this turn its first Resume. A typed `/agent`
 * switch line (`meta.announced`) stops it too, though the picker's switch
 * notice is walked past: the next start runs on the agent just typed.
 */
export function sessionStartFailureStreak(messages: readonly ChatMessage[]): number {
  let streak = 0
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role === 'error') {
      if (isSessionStartFailed(m)) { streak++; continue }
      break
    }
    if (isStopEvent(m)) break
    if (m.role === 'nudge' || m.role === 'subagent') break
    if (injectOpensTurn(m as { role: string; meta?: Record<string, unknown> | null })) break
    // A typed `/agent` switch line puts the next start on another agent.
    if (m.role === 'assistant' && (m.meta as { announced?: unknown } | undefined)?.announced === true) break
    if ((m.role === 'user' || m.role === 'assistant') && m.content) {
      if (m.role === 'assistant' && isSystemNoticeKind(m.kind ?? (m.meta as { kind?: string } | undefined)?.kind)) continue
      if (isGatewaySubagentCard(m)) continue
      break
    }
  }
  return streak
}

/**
 * Localised, Resume-worded copy for a known gateway retry row, or `null` for
 * anything else. Call it ONLY for a row that renders the Resume button: on a
 * row with no control (a settled or historical error, or a surface with no turn
 * to resume) the wire text must stand, because "resume to pick up where it
 * stopped" beside nothing sends the reader looking for a button that is not
 * there. The wire shapes are the gateway-notice legacy table
 * (`gatewayNotice.ts`), so this and the transcript resolver read one table.
 */
export function retryProse(content: string): string | null {
  return resumeProseFor(content)
}
