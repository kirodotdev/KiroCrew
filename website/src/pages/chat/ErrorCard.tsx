import { memo, useState, type ReactNode } from 'react'
import { KiroSignInStrip, requestIdOf } from '../../components/KiroSignInDialog'
import KiroCliSignInRow from './KiroCliSignInRow'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ChevronRight, ExternalLink, FileText, FolderOpen, Loader2, MessageSquarePlus, RotateCw, Settings, ShieldCheck, SlidersHorizontal, Wand2 } from 'lucide-react'

import { ApiError, apiErrorCode } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { crewDisplayName } from '../../components/AgentSelector'
import { membersRosterQuery } from '../../api/membersQuery'
import { useListedHarnessNames } from '../../components/agentHarness/useListedHarnessNames'
import { reportForError } from '../../utils/errorReport'
// The shared two-step restart control. Its module holds only the About panel's
// update actions (shared components and the api client), not the Settings page.
import { RestartGatewayButton } from '../settings/AboutPanelUpdateFlow'
import { CopyCommandButton } from '../../components/settingRef/CopyCommandButton'
import { fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { pathBasename, stripTrailingSeparators } from '../../utils/pathBasename'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { chatErrorDisplayText } from '../../lib/chatErrorRecovery'
import { LimitContinueRow } from './LimitContinueRow'
import { isStopEvent } from '../../lib/stopEvent'
import { isGatewaySubagentCard } from '../../lib/subagentCompletion'
import { isSystemNoticeKind } from '../../lib/systemNotice'
import type { ChatMessage } from '../../types'
import type { OpenMateSessionsState } from '../../lib/crewMode'
import { settingsPath } from '../../components/settingsPath'
import { AGENT_HARNESS_SETTINGS_TAB } from '../developer/kiroSignInLink'
import { withOriginLink } from '../../components/withOriginLink'
import { SessionTurnLimitButton } from '../../components/SessionTurnLimitMenu'
import { AgentSpecChoiceCard, agentSpecAmbiguity } from './AgentSpecChoiceCard'
import { injectOpensTurn } from './RecoveryCard'
import { usePaneOnline } from '../../lib/offlineReading'
import { offlineProps } from '../../utils/offline'
import { HostSandboxUnavailableCard, isHostSandboxUnavailable } from './HostSandboxUnavailableCard'
import { resumeProseFor, toolLimitsHarnessIds, toolLimitsNamedText } from './gatewayNotice'
import { fmtMessageTime, fmtMessageTimeFull } from './messageTime'
import { useRowDisclosure } from './rowDisclosure'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { useRestartRefusal } from '../../hooks/useRestartRefusal'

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
const CAPABILITY_REFUSAL_COPY = {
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
const limitResetIso = (meta: ChatMessage['meta']): string | undefined =>
  limitResetAt(meta) === undefined ? undefined : String((meta as { reset_at?: unknown }).reset_at)

/** The one read-only line a usage-limit card adds under the provider's sentence.
 *  A Kiro 402 names no reset: the usage bars show its window's instead. */
function LimitResetLine({ meta }: { meta: ChatMessage['meta'] }) {
  const time = limitResetTime(meta)
  if (!time) return null
  return (
    <div className="text-[12px] leading-5 text-muted mt-1" data-testid="error-card-limit-reset">
      {i18nT('pages.chat.errorCard.limit_resets_at', { time })}
    </div>
  )
}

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

/** The catalog key of a session-start notice row, or `''`. The Older Sessions
 *  preview reads it too, so a stored row shows the same copy there. */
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

export interface ErrorCardProps {
  /**
   * Server- or client-authored error prose; typed diagnostic prefixes are
   * display-only. Rendered verbatim, except that on a row offering Resume a
   * known gateway "please retry" string is shown as its localised Resume-worded
   * equivalent (see {@link retryProse}).
   */
  content: string
  /**
   * The same notice worded for a row that offers Resume, when the caller has
   * already localized `content` (a gateway notice row, `gatewayNotice.ts`).
   * Shown in place of `content` only beside the Resume button.
   */
  resumeContent?: string
  meta?: ChatMessage['meta']
  /**
   * True on a `model_unentitled` row rendered by a surface that cannot offer
   * one or both fix actions (a pane has no picker; an embed or popout has no
   * settings route). The prose still names "the model picker" and "Settings →
   * Chat", so the card says where those live instead of leaving the reader
   * with an instruction and nothing to press.
   */
  unentitledElsewhere?: boolean
  /**
   * Continue handler. Passed ONLY for the newest error row of a slot whose last
   * turn ended without a reply — a historical error further up the transcript is
   * settled and must not offer to resume anything.
   */
  onContinue?: () => void
  /** True while a continue request is in flight, so the press cannot double-fire. */
  continuing?: boolean
  /**
   * The fix affordances for a model-entitlement rejection. When set, the card
   * offers them INSTEAD of Continue: the backend has said retrying cannot help,
   * so a resume button on this row would only replay the same rejection.
   * `onPickModel` opens the session's model picker; `onOpenDefaultModel` deep
   * links to Settings → Chat → Default Model, the value every new session
   * inherits and the one that keeps re-creating this error until it changes.
   */
  onPickModel?: () => void
  onOpenDefaultModel?: () => void
  /**
   * The fix affordance for an `auth_required` row: deep link to the Kiro
   * sign-in card in Settings, where the user signs in to Kiro Crew's own
   * identity again. Offered INSTEAD of Continue (until `signInWorks`) for the
   * same reason as the entitlement actions -- a retry hits the same signed-out
   * wall -- and on EVERY such row, because a lapsed sign-in is settled state
   * the user still has to act on. Omitted on a surface with no settings route (embed, popout).
   */
  onOpenSignIn?: () => void
  /** A `kiro_cli_sign_in` row: one line and kiro-cli's two sign-in commands. */
  kiroCliSignIn?: boolean
  /** A `kiro_cli_sign_in` row from kiro-cli's relay: it also offers Kiro Crew's own sign-in. */
  kiroCliCrewSignIn?: boolean
  /** The row's untranslated text, where a translated notice dropped its request id. */
  rawContent?: string
  /**
   * True on an `auth_required` row whose sign-in the host has read as working
   * again: the row's line says so, and `onContinue`'s Resume gets a row of its
   * own under the kept Sign in button, since a retry no longer meets that wall.
   */
  signInWorks?: boolean
  /**
   * The failed read of whether that sign-in works again: shown under the
   * row's text on a surface with no app-level sign-in notice (embed, popout).
   */
  signInCheckError?: Error | null
  /**
   * True on the newest `session_start_failed` row when the same session start
   * has already failed `SESSION_START_REPEAT_REFUSAL_AT` times in a row with
   * nothing but Resume presses between the attempts. The host withholds
   * `onContinue` for that row (the server refuses the re-run too, with
   * `session_start_repeat`), and this flag makes the card say WHY there is no
   * Resume and what does end it: restarting the gateway. Without it the row
   * would be a bare red line where the button used to be, and the loop from
   * the field report -- Resume, same 90 s wall, Resume -- would simply become
   * a dead end with no next step on it.
   */
  sessionStartRepeat?: boolean
  /**
   * The newest row is an `install_removed` start refusal whose gateway said a
   * restart from it can run. With `onRestartGateway` the card is the restart
   * card, and its one sentence names the button it shows.
   */
  installRemovedRestart?: boolean
  /**
   * The in-product remedy for a `sessionStartRepeat` row: restart the gateway
   * (`POST /api/restart`) through the shared two-step `RestartGatewayButton`.
   * Omitted on a surface that cannot drive the gateway (embed, popout); the
   * card then keeps the terminal hint, with a copy control on its command chip.
   *
   * Only the server's 200 means the restart was accepted: any rejection (the
   * endpoint's own refusal of a restart that cannot run, or a gateway that
   * never answered) is shown as a failure, never as a restart under way.
   */
  onRestartGateway?: () => Promise<unknown>
  /**
   * The non-inference exit for a `usage_limit` row in a slot the header's
   * "Request a Feature" action created (#13342): the repo's feature-request
   * issue form. That action is an agent turn by design, so a spent allowance
   * refuses it -- and this row was where the request dead-ended, at the one
   * moment the user had no inference left. Offered INSTEAD of Continue, which
   * would replay the rejection; the backend's own sentence (which limit, the
   * request id) stays. The host passes it only for that slot: a usage limit in
   * an ordinary chat has no form to offer and keeps today's card.
   */
  featureRequestFormUrl?: string
  /**
   * The chat this card's usage-limit row belongs to, on the chat's newest error
   * row. With a reset time ahead on a row that can be resumed, the card adds
   * "Continue automatically after <time>" beside Resume (see `LimitContinueRow`).
   * While the gateway holds such a wait the card keeps its Cancel, even once the
   * reset has passed or the chat cannot be resumed right now. Omitted anywhere
   * else, so no other card changes.
   */
  limitContinueSlot?: string
  /**
   * Set beside `featureRequestFormUrl` when the row is a `kiro_cli_missing`
   * start failure rather than a spent allowance: the same form is offered, and
   * only the hint and the link label change, since the usage-limit copy (no
   * monthly usage spent) does not describe a host with no kiro-cli.
   */
  kiroCliMissing?: boolean
  /**
   * The fix affordance for a capability refusal row (`capabilityRefusal`):
   * open where this member's fix lives. Offered INSTEAD of Continue: a retry
   * repeats the same check. Omitted on a surface with no crew editor route
   * (embed, popout) and for a code whose fix is outside the dashboard.
   */
  onOpenCapabilities?: () => void
  /** Opens where a tool-limits refusal's agent harness is picked: the bot's
   *  settings for a bot's chat (`meta.member`), else Settings → Agent Harness. */
  onOpenToolLimits?: () => void
  /**
   * For a `private_template_shadowed` row: open the project agent file that
   * hides the member's own one, in the side panel. Omitted when no absolute
   * path can be built from the row or the surface opens no files.
   */
  onOpenFile?: () => void
  /**
   * The fix affordance for a `project_identity_changed` row that names the
   * bot's project: switch this chat to it. Omitted where this surface does not
   * own the chat's project picker, or while the picker is locked.
   */
  onSwitchProject?: (project: string) => void
  /**
   * The same row's fix when it names no project: open this chat's project
   * picker. Same surface rule as `onSwitchProject`.
   */
  onOpenProjectPicker?: () => void
  /**
   * The fix affordance for a `turn_timeout` row: open Settings → Chat →
   * Advanced on the Turn Time Limit field, the setting that decides how long
   * a turn may run. Offered BESIDE Resume, not instead of it: resuming is
   * still the way to finish this turn, and the setting is how the next long
   * one avoids the cut. Omitted on a surface with no settings route.
   */
  onOpenTurnLimit?: () => void
  /**
   * The other fix for a `turn_timeout` row: the session whose turn stopped.
   * With it, the card's limit control becomes a menu offering that session's
   * own turn time limit, with the Settings link (every session) inside it.
   */
  turnLimitSlot?: string
  /**
   * The fix for the newest `context_overflow` row: drop this slot's native
   * conversation so the next message starts a fresh one, seeded from a text
   * recap of the transcript (images left out). Offered INSTEAD of Resume, which
   * would re-send the history that overflowed. Omitted on a settled row.
   */
  onFreshSession?: () => void
  /** Where that press stands: `pending` while the request runs, `done` once the
   *  session was reset (the card then says to send the message again). */
  freshSession?: FreshSessionState
  /**
   * The fix for the newest `image_repair` row: downscale the oversized images in
   * this slot's transcript in place, then re-issue the interrupted turn. Offered
   * INSTEAD of Resume, which would re-send the history whose image overflowed the
   * provider's many-image pixel cap. Loses no turns, unlike `onFreshSession`.
   * Omitted on a settled row.
   */
  onRepairImages?: () => void
  /** Where that press stands: `pending` while the repair + re-issue runs, `done`
   *  once the turn was re-issued against the repaired conversation. */
  repairImages?: RepairImagesState
  /** Internal: render a `host_sandbox_unavailable` row as every other row, the
   *  machine owner's view (`HostSandboxUnavailableCard`). */
  hostSandboxOwnerView?: boolean
  /**
   * Every row of the run of identical failures this card stands for, oldest
   * (this row) first (`errorRuns.ts`). The card then says how many times it
   * happened and when the newest did, and lists each attempt's time when
   * expanded. Omitted for a row that is a card of its own.
   */
  attempts?: readonly Pick<ChatMessage, 'ts'>[]
  /** The row's disclosure key, so an expanded attempt list survives a remount. */
  disclosureKey?: string
}

/** The run line of a card that stands for several identical failures. */
function RunAttempts({ attempts, disclosureKey }: { attempts: readonly Pick<ChatMessage, 'ts'>[]; disclosureKey?: string }) {
  const [open, setOpen] = useRowDisclosure(disclosureKey, false)
  return (
    <div className="text-[12px] leading-5 text-muted mt-1" data-testid="error-card-run">
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        className="inline-flex items-center gap-1 text-left hover:text-text transition-colors"
        data-testid="error-card-run-toggle"
      >
        <ChevronRight size={12} className={`lucide-inline shrink-0 transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden="true" />
        {i18nT('pages.chat.errorCard.repeated_in_a_row', { count: attempts.length, time: fmtMessageTime(attempts[attempts.length - 1].ts) })}
      </button>
      {open && (
        <ol className="list-decimal pl-8" data-testid="error-card-run-attempts">
          {attempts.map((a, i) => (
            <li key={i}><time dateTime={a.ts} title={fmtMessageTimeFull(a.ts)}>{fmtMessageTime(a.ts)}</time></li>
          ))}
        </ol>
      )}
    </div>
  )
}

/** The tool-limits button's label: the bot as the roster names it
 *  (`crewDisplayName`), else its key while the roster loads or lacks it. */
function OpenBotLabel({ member }: { member: string }) {
  const { data } = useQuery(membersRosterQuery)
  const row = Array.isArray(data) ? data.find(r => r.name === member) : undefined
  return <>{i18nT('pages.chat.errorCard.open_crewmate', { name: (row && crewDisplayName(row)) || member })}</>
}

/** A tool-limits row's text naming the harnesses in *ids* that Settings → Agent
 *  Harness lists (`useListedHarnessNames`); *fallback*, which names none, when
 *  none is left, while the page's reads are in flight, or when its config read
 *  fails. */
function ToolLimitsText({ ids, meta, fallback }: { ids: readonly string[]; meta: ChatMessage['meta']; fallback: string }) {
  const names = useListedHarnessNames(ids)
  return <>{withOriginLink(toolLimitsNamedText(meta, names) ?? fallback)}</>
}

// No `shrink-0` and no `truncate`: every action sits in a flex row, and a
// label longer than the card (the feature-request form's, which names its
// destination and its cost, runs 44 chars in English and 62 in German) must
// break into lines inside the card rather than run past its edge. The control
// shrinks to its longest word and `text-balance` splits the label into two
// even lines instead of a long line and a stray word. The icon beside the
// label keeps its own `shrink-0`, so only the text gives.
const ACTION_BTN =
  'inline-flex items-center gap-2 text-[12px] leading-5 font-medium text-balance px-3 py-1 rounded-md border-none cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed transition-colors'

/** The restart hint with its command as a `<code>` chip. The command is
 *  interpolated verbatim (never translated) inside the `i18nT` call, and the
 *  chip's position is found by rendering the same key once more with a
 *  sentinel in the placeholder's place, so the chip lands wherever the
 *  translation put `{{command}}`; a catalog that dropped the placeholder
 *  renders the sentence unchanged rather than nothing. The two `i18nT` calls
 *  are the only place the command text lives in this module. */
// Literal keys so `check-i18n-keys.mjs` resolves them statically: the terminal
// hint for whoever reads the card; the refused variant, addressed to the
// person who runs the gateway (a refused viewer cannot run the command); and
// the retry variant beside a button that can still work.
const RESTART_HINT_KEYS = {
  terminal: 'pages.chat.errorCard.session_start_repeat_hint',
  refused: 'pages.chat.errorCard.restart_gateway_refused_hint',
  retry: 'pages.chat.errorCard.restart_gateway_retry_hint',
} as const

function restartHint(variant: keyof typeof RESTART_HINT_KEYS = 'terminal'): ReactNode {
  const key = RESTART_HINT_KEYS[variant]
  // The retry line quotes the button by its own catalog label, so the words
  // always match what the shared RestartGatewayButton actually shows.
  const button = i18nT('pages.settings.aboutPanel.restart_gateway')
  const text = i18nT(key, { command: 'kirocrew restart', button })
  const marked = i18nT(key, { command: '\u0000', button })
  const at = marked.indexOf('\u0000')
  if (at < 0) return text
  const tail = marked.length - at - 1
  const command = text.slice(at, text.length - tail)
  if (!command) return text
  return (
    <>
      {text.slice(0, at)}
      <code className="font-mono text-[12px] px-1 py-0.5 rounded bg-bg-elevated ring-1 ring-inset ring-border" data-testid="error-card-restart-command">
        {command}
      </code>
      {/* The shared command copy control (SettingRef's): it paints a tick only
          when the clipboard took the text, and a cross when it did not. */}
      <span className="inline-flex align-middle ml-1" data-testid="error-card-restart-command-copy">
        <CopyCommandButton text={command} />
      </span>
      {text.slice(text.length - tail)}
    </>
  )
}

/**
 * The repeat-start card on a surface that can drive the gateway. The restart
 * is the shared `RestartGatewayButton` (Settings → About and the speech
 * settings use the same one), so the press is the same two-step arm
 * everywhere: a restart interrupts everything running on the gateway, so one
 * stray click must not do it.
 *
 * Phases: offered → restarting (button gone, so a second press cannot queue a
 * second restart); or failed. A real restart always pushes a `restarting`
 * progress step, which arms the update reload latch, so the page reloads on
 * reconnect and that reload ends the flow, as it does for Settings → About.
 *
 * A `useMutation`: while the browser is offline the mutation waits paused
 * instead of failing, so the card never claims a restart it has not sent.
 * Only the server's 200 counts as accepted: the endpoint refuses a restart
 * that cannot run (a broken launcher or interpreter) before it answers, so
 * any rejection is a failure, shown through `ErrorNotice` with no agent
 * hand-off.
 */
/** `POST /api/restart`'s refusal codes for a restart that cannot run on this
 *  install (`_resolve_restart_target`): pressing again meets the same refusal. */
const CANNOT_RUN_CODES: ReadonlySet<string> = new Set(['restart_launcher_invalid', 'restart_interpreter_missing'])

function RestartGatewayCard({ displayText, onRestartGateway, installRemoved = false }: {
  displayText: string
  onRestartGateway: () => Promise<unknown>
  /** The install this gateway runs from was removed (`install_removed`): the
   *  prose already says what to press, the cost line stays beside the button,
   *  and a restart that cannot run leaves the quit-and-open step. */
  installRemoved?: boolean
}) {
  const [restarting, setRestarting] = useState(false)
  // The failure, and the one next step it leaves. `owner`: the owner gate
  // refused this viewer, so only whoever runs the gateway can act. `terminal`:
  // the endpoint refused a restart that cannot run here (its 409 codes for a
  // broken launcher or interpreter), so pressing again fails the same way. Both drop
  // the button. `retry`: anything else, where a second press can work.
  const [failure, setFailure] = useState<{ title: string; detail: string; next: 'owner' | 'terminal' | 'retry' } | null>(null)
  const restartRefusal = useRestartRefusal(detail => {
    setRestarting(false)
    setFailure({ title: i18nT('pages.chat.errorCard.restart_gateway_failed'), detail, next: 'retry' })
  })
  const restart = useMutation({
    mutationFn: onRestartGateway,
    onMutate: () => { setFailure(null); restartRefusal.begin() },
    onSuccess: () => setRestarting(true),
    onError: (e: unknown) => {
      restartRefusal.end()
      // Declining the "work is running" confirmation (raised by the client's
      // restart wrapper) is a quiet cancel: no failure card.
      if (e instanceof WorkConfirmDeclined) return
      // The owner gate's 403 only. A lapsed dashboard cookie also answers 403
      // (`authRequired`), but the client refreshes that in the background, so
      // the next press can pass and the button must stay.
      const refused = e instanceof ApiError && e.status === 403 && !e.authRequired
      const cannotRun = CANNOT_RUN_CODES.has(apiErrorCode(e))
      setFailure({
        title: refused ? i18nT('pages.chat.errorCard.restart_gateway_refused_title') : i18nT('pages.chat.errorCard.restart_gateway_failed'),
        detail: e instanceof ApiError ? e.message : '',
        next: refused ? 'owner' : cannotRun ? 'terminal' : 'retry',
      })
    },
  })
  const button = (
    <div className="flex flex-wrap items-center gap-2">
      <RestartGatewayButton
        primary
        pending={restart.isPending}
        restarting={false}
        onConfirm={() => restart.mutate()}
        testId="error-card-restart-gateway"
      />
    </div>
  )
  // What the press costs, beside the button in the first and retry states.
  // The install-removed card's red line already says to press, so its grey
  // line keeps only the cost.
  const costLine = installRemoved
    ? i18nT('pages.chat.gatewayNotice.install_removed_restart_cost')
    : i18nT('pages.chat.errorCard.session_start_repeat_restart_hint')
  let body: ReactNode
  if (restarting) {
    body = (
      <div className="text-[13px] leading-5 text-text flex items-center gap-1.5" role="status" data-testid="error-card-restarting">
        <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
        {i18nT('pages.chat.errorCard.restart_gateway_restarting')}
      </div>
    )
  } else if (failure) {
    // The plain-words title leads; the server's own sentence (the diagnostic)
    // follows below it. One next step under it, never two that disagree: a
    // refused viewer gets the line for whoever runs the gateway, a restart
    // that cannot run here gets the terminal, anyone else gets "try again, or
    // use a terminal" beside the button. With no server
    // sentence (a network error) the title alone is the message, said once.
    const hasDetail = Boolean(failure.detail) && failure.detail !== failure.title
    // A removed install whose restart cannot run: the server's cause sentence
    // adds nothing to the one step left, quitting and opening the app again.
    const quitInstead = installRemoved && failure.next === 'terminal'
    body = (
      <>
        <ErrorNotice
          title={hasDetail && !quitInstead ? failure.title : undefined}
          message={hasDetail && !quitInstead ? failure.detail : failure.title}
          messagePlacement="below"
          variant="inline"
          noHandoffReason="This card exists because this chat's agent session cannot start; an Ask-the-agent chat would need the same start and fail the same way."
          testId="error-card-restart-failed"
        />
        {failure.next === 'owner' ? (
          <div className="text-[13px] leading-5 text-text" data-testid="error-card-restart-refused-hint">
            {restartHint('refused')}
          </div>
        ) : failure.next === 'terminal' ? (
          // A removed install's quit step is the red line itself (`prose`).
          installRemoved ? null : (
            <div className="text-[13px] leading-5 text-text" data-testid="error-card-session-start-repeat-hint">
              {restartHint('terminal')}
            </div>
          )
        ) : (
          <>
            {/* The cost line stays wherever the button does: a retry is the
                same disruptive restart, so it must be decided with the same
                warning in view. */}
            <div className="text-[13px] leading-5 text-text" data-testid="error-card-session-start-restart-hint">
              {costLine}
            </div>
            <div className="text-[13px] leading-5 text-text" data-testid="error-card-restart-retry-hint">
              {restartHint('retry')}
            </div>
            {button}
          </>
        )}
      </>
    )
  } else {
    // The press stops every other chat's running turn, which the person
    // cannot see from here, so the cost line sits above the button on both cards.
    body = (
      <>
        <div className="text-[13px] leading-5 text-text" data-testid="error-card-session-start-restart-hint">
          {costLine}
        </div>
        {button}
      </>
    )
  }
  // A removed install's red line names the press; once a refusal drops the
  // button it must not say "Press" any more. A restart that cannot run leaves
  // quitting and opening the app again; a viewer the owner gate refused keeps
  // only the cause, and the line below names who can restart.
  const prose = installRemoved && failure?.next === 'terminal'
    ? i18nT('pages.chat.gatewayNotice.install_removed_quit')
    : installRemoved && failure?.next === 'owner'
      ? i18nT('pages.chat.gatewayNotice.install_removed_cause')
      : displayText
  return (
    <div
      className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
      data-testid="error-card"
      data-session-start-repeat={installRemoved ? undefined : 'true'}
      data-install-removed={installRemoved ? 'true' : undefined}
    >
      {/* Muted once the restart is accepted: the failure it reports is being
          fixed, and red text above the restarting line reads as still broken. */}
      <div className={`${restarting ? 'text-muted' : 'text-danger'} text-[13px] leading-5 min-w-0`} style={{ overflowWrap: 'anywhere' }} data-testid="error-card-session-start-prose">
        {withOriginLink(prose)}
      </div>
      {body}
    </div>
  )
}
/**
 * The error row in a chat transcript.
 *
 * When the turn is genuinely resumable the card carries a Resume action beside
 * the prose, and the gateway's own "please retry" wording is swapped for
 * catalog copy that names the same verb ({@link retryProse}), so the banner
 * never says "retry" next to a control that says "Resume". A row with no
 * Resume control keeps the gateway text as written.
 *
 * The button is deliberately absent rather than disabled when the turn is not
 * resumable — a permanently greyed control on a red card reads as a broken
 * feature, and there is no state the user could reach that would enable it.
 *
 * A model-entitlement rejection is the one error whose fix is NOT a retry, so
 * its row swaps Resume for the two actions that actually end it: pick a model
 * the account is served, and change the default the next session would start on.
 */
export const ErrorCard = memo(function ErrorCard(props: ErrorCardProps) {
  // Repair images and Start a fresh session ask the gateway, so an embedded
  // pane offline holds them; reading the card and its links stays.
  const paneOnline = usePaneOnline()
  const {
    content: wireContent,
    resumeContent,
    meta,
    onContinue,
    continuing,
    onPickModel,
    onOpenDefaultModel,
    onOpenSignIn,
    kiroCliSignIn,
    kiroCliCrewSignIn,
    rawContent,
    signInWorks,
    signInCheckError,
    unentitledElsewhere,
    featureRequestFormUrl,
    limitContinueSlot,
    kiroCliMissing,
    sessionStartRepeat,
    installRemovedRestart = false,
    onRestartGateway,
    onOpenCapabilities,
    onOpenFile,
    onSwitchProject,
    onOpenProjectPicker,
    onOpenToolLimits,
    onOpenTurnLimit,
    turnLimitSlot,
    onFreshSession,
    freshSession = 'idle',
    onRepairImages,
    repairImages = 'idle',
    hostSandboxOwnerView,
    attempts,
    disclosureKey,
  } = props
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  if (isHostSandboxUnavailable(meta) && !hostSandboxOwnerView) {
    // The host cannot build an OS sandbox: the owner keeps this card as it is,
    // anyone else gets one line naming whom to ask.
    return (
      <HostSandboxUnavailableCard
        meta={meta}
        onContinue={onContinue}
        continuing={continuing}
        ownerView={<ErrorCard {...props} hostSandboxOwnerView />}
      />
    )
  }
  // Swap the gateway's "please retry" wording ONLY on a row that renders the
  // Resume button. A row with no control keeps the wire text: telling the
  // reader to resume beside nothing is worse than the mismatch it would fix.
  const startNotice = startNoticeKey(meta)
  const content = startNotice
    ? i18nT(startNotice)
    : (onContinue && (resumeContent ?? retryProse(wireContent))) || wireContent
  if (featureRequestFormUrl) {
    // A feature request the plan could not afford: the one action that still
    // ends it is the tracker's own form, which needs no agent turn. The prose
    // (the provider's sentence, request id included) stays first, the one-line
    // explanation says why a form and not a retry, and the link is styled as
    // the row's primary action so it reads as the way forward rather than a
    // footnote. A plain anchor, like Report a Problem's issue link: the desktop
    // shell routes `_blank` to the system browser, and `noopener noreferrer`
    // hands the new tab no handle back to this window.
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
        data-usage-limit-fallback="true"
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {content}
          <LimitResetLine meta={meta} />
        </div>
        <div className="text-[12px] leading-5 text-muted" data-testid="error-card-feature-request-hint">
          {i18nT(kiroCliMissing ? 'pages.chat.errorCard.feature_request_form_cli_missing_hint' : 'pages.chat.errorCard.feature_request_form_hint')}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <a
            href={featureRequestFormUrl}
            target="_blank"
            rel="noopener noreferrer"
            className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover no-underline`}
            data-testid="error-card-feature-request-form"
          >
            <ExternalLink size={12} className="lucide-inline shrink-0" aria-hidden="true" />
            {i18nT(kiroCliMissing ? 'pages.chat.errorCard.feature_request_form_cli_missing' : 'pages.chat.errorCard.feature_request_form')}
          </a>
        </div>
      </div>
    )
  }
  const contested = agentSpecAmbiguity({ meta })
  if (contested) {
    // Several spec files declare the agent's name and nothing chooses one: the
    // card lists them, and pinning one restarts the session through Resume.
    return <AgentSpecChoiceCard ambiguity={contested} onRetry={onContinue} />
  }
  const refusal = capabilityRefusal({ meta })
  if (refusal) {
    // The localized copy replaces the backend's English row. `file` is the
    // basename a `private_template_shadowed` row carries, `project` the project
    // it lives in, or the saved project a `project_identity_changed` row names
    // (empty: none was saved).
    const refusalMeta = meta as { file?: unknown; project?: unknown; member?: unknown } | undefined
    const refusalVars = {
      file: String(refusalMeta?.file ?? ''),
      project: String(refusalMeta?.project ?? ''),
      name: String(refusalMeta?.member ?? ''),
      field: i18nT('pages.kiroCrewAgentsPage.built_from'),
    }
    const FixIcon = refusal.fix === 'member' ? Settings : ShieldCheck
    const projectChanged = refusal.code === 'project_identity_changed'
    const switchProject = projectChanged && refusalVars.project && onSwitchProject
      ? () => onSwitchProject(refusalVars.project)
      : projectChanged && !refusalVars.project ? onOpenProjectPicker : undefined
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
        data-capabilities-changed="true"
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {refusal.code === 'project_identity_changed' && !refusalVars.project
            ? i18nT('pages.chat.errorCard.capabilities_project_changed_other', refusalVars)
            : refusal.code === 'foreign_private_copy' && !refusalVars.name
              ? i18nT('pages.chat.errorCard.capabilities_foreign_copy_unnamed', refusalVars)
              : i18nT(CAPABILITY_REFUSAL_COPY[refusal.code], refusalVars)}
        </div>
        {switchProject && (
          <div className="flex flex-wrap items-center gap-2">
            <Btn
              type="button"
              primary
              onClick={switchProject}
              className={`${ACTION_BTN} max-w-full min-w-0 text-left`}
              data-testid="error-card-switch-project"
            >
              <FolderOpen size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              <span className="min-w-0" style={{ overflowWrap: 'anywhere' }} data-testid="error-card-switch-project-label">
                {refusalVars.project
                  ? i18nT('components.folderProjectHint.use_folder_project', { folder: pathBasename(stripTrailingSeparators(refusalVars.project)) || refusalVars.project })
                  : i18nT('pages.chat.errorCard.choose_project')}
              </span>
            </Btn>
          </div>
        )}
        {onOpenCapabilities && refusal.fix && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onOpenCapabilities}
              className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
              data-testid="error-card-open-capabilities"
            >
              <FixIcon size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              {refusal.fix === 'member'
                ? i18nT('pages.chat.errorCard.open_crewmate', { name: refusalVars.name })
                : i18nT('pages.chat.errorCard.open_capabilities')}
            </button>
          </div>
        )}
        {onOpenFile && refusal.code === 'private_template_shadowed' && (
          <div className="flex flex-wrap items-center gap-2">
            <Btn
              primary
              type="button"
              onClick={onOpenFile}
              className={ACTION_BTN}
              data-testid="error-card-open-file"
            >
              <FileText size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              {i18nT('components.openFileChips.open_file')}
            </Btn>
          </div>
        )}
      </div>
    )
  }
  const resumeButton = onContinue && (
    <button
      type="button"
      onClick={onContinue}
      disabled={continuing}
      className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
      title={i18nT('pages.chat.errorCard.resume_hint')}
      data-testid="error-card-continue"
    >
      {continuing
        ? <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
        : <RotateCw size={12} className="lucide-inline shrink-0" aria-hidden="true" />}
      {i18nT('pages.chat.errorCard.resume')}
    </button>
  )
  const signInCheckNotice = signInCheckError && (
    <div className="mt-1">
      <ErrorNotice
        title={signInCheckError.message ? i18nT('components.kasLogin.sign_in_status_unavailable') : undefined}
        message={signInCheckError.message || i18nT('components.kasLogin.sign_in_status_unavailable')}
        report={reportForError(signInCheckError)}
        messagePlacement="below"
        variant="inline"
        noHandoffReason="This row says the agent's Kiro sign-in failed and no read has shown it working since; on KAS the Ask-the-agent chat runs as that same sign-in and would fail the same way."
        testId="error-card-sign-in-check-failed"
      />
    </div>
  )
  if (kiroCliSignIn) {
    return (
      <KiroCliSignInRow fallback={content} crewSignIn={kiroCliCrewSignIn} />
    )
  }
  if (onOpenSignIn) {
    // Kiro Crew's own sign-in stopped working: one line and the shared sign-in
    // dialog, opened over the stored (refused) sign-in. The request id stays
    // behind a copy control. Once the host reads the sign-in as working, the
    // line says so and Resume sits on its own row under Sign in.
    return (
      <div className="self-center w-full max-w-full min-w-0" data-testid="error-card" data-auth-required="true">
        <KiroSignInStrip
          title={signInWorks ? content : i18nT('components.kiroSignInPrompt.keep_title')}
          teammateTitle={signInWorks ? undefined : i18nT('components.kasLogin.crew_signed_out')}
          reauth
          requestId={requestIdOf(rawContent ?? wireContent)}
          testId="error-card-sign-in"
          action={signInWorks ? resumeButton : undefined}
        />
      </div>
    )
  }
  const displayText = chatErrorDisplayText(content, meta)
  if (onRepairImages) {
    // An image already in the history is over the provider's many-image pixel
    // cap, so the turn was refused. The fix downscales the oversized images in
    // place and re-issues the turn -- no turns lost -- so the prose (the
    // backend's own sentence) stays first and the button offers the recovery.
    const pending = repairImages === 'pending'
    const doneResumed = repairImages === 'done'
    const doneNotResumed = repairImages === 'done_not_resumed'
    // The repair itself was refused (a 409): the button would only fail the
    // same way, so it is dropped. The shared refused-press notice above the
    // composer carries the reason and the operator remedy.
    const notPersistent = repairImages === 'failed_not_persistent'
    const failed = repairImages === 'failed' || notPersistent
    // Settled means the images were repaired, whether or not the turn restarted:
    // the card drops its danger colours and the ready line becomes the body.
    // A refused repair whose fresh-session way out has completed is settled too:
    // the failure is over, so the "ready" confirmation must not sit in a red box.
    const freshDone = failed && freshSession === 'done'
    const settled = doneResumed || doneNotResumed || freshDone
    // The card drops its danger colours whenever it is NOT presenting a live
    // failure: once settled, and also WHILE a repair is pending — a repair in
    // progress is "working on it", not "still broken", so a red box next to the
    // spinner reads as both at once. The failed state keeps the danger colours
    // (the failure is real until the fresh-session way out completes -> settled).
    const calm = settled || pending
    const hintKey = doneResumed
      ? 'pages.chat.errorCard.repair_images_done'
      : doneNotResumed
        ? 'pages.chat.errorCard.repair_images_done_not_resumed'
        : notPersistent
          ? 'pages.chat.errorCard.repair_images_not_persistent'
          : failed
            ? 'pages.chat.errorCard.repair_images_failed'
          : 'pages.chat.errorCard.repair_images_hint'
    return (
      <div
        className={`${calm ? 'bg-bg-elevated ring-border' : 'bg-danger-subtle ring-danger/20'} ring-1 ring-inset forced-colors:border rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in`}
        data-testid="error-card"
        data-image-repair="true"
        data-repair-images={repairImages}
      >
        {!settled && !failed && !pending && (
          <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
            {withOriginLink(displayText)}
          </div>
        )}
        {!freshDone && (
          <div className={`text-[12px] leading-5 ${settled ? 'text-text font-medium' : 'text-muted'}`} data-testid="error-card-repair-images-hint" aria-live="polite">
            {i18nT(hintKey)}
          </div>
        )}
        {!settled && !failed && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onRepairImages}
              disabled={pending}
              {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.continue')))}
              className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
              data-testid="error-card-repair-images"
            >
              {pending
                ? <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
                : <Wand2 size={12} className="lucide-inline shrink-0" aria-hidden="true" />}
              {i18nT(pending ? 'pages.chat.errorCard.repair_images_pending' : 'pages.chat.errorCard.repair_images')}
            </button>
          </div>
        )}
        {/* The images were repaired but the turn did not restart (a turn raced):
            keep a Resume affordance rather than leaving the user with a card that
            claims work is running when nothing is. */}
        {doneNotResumed && onContinue && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onContinue}
              disabled={continuing}
              className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
              data-testid="error-card-repair-images-resume"
            >
              {continuing
                ? <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
                : <RotateCw size={12} className="lucide-inline shrink-0" aria-hidden="true" />}
              {i18nT('pages.chat.errorCard.resume')}
            </button>
          </div>
        )}
        {/* The repair itself was refused (a prior backup blocks a second
            repair): the Repair button is gone, so offer a fresh session as the
            way forward rather than leaving the card a dead end. The fresh-session
            press reports its own progress (spinner, then a ready line) so it is
            not a button that appears to do nothing. */}
        {failed && onFreshSession && freshSession === 'done' && (
          <div className="text-[12px] leading-5 text-text font-medium" aria-live="polite" data-testid="error-card-repair-images-fresh-session-done">
            {i18nT('pages.chat.errorCard.fresh_session_done')}
          </div>
        )}
        {failed && onFreshSession && freshSession !== 'done' && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={onFreshSession}
                disabled={freshSession === 'pending'}
                {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.create_sessions')))}
                className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
                data-testid="error-card-repair-images-fresh-session"
              >
                {freshSession === 'pending'
                  ? <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
                  : <MessageSquarePlus size={12} className="lucide-inline shrink-0" aria-hidden="true" />}
                {i18nT('pages.chat.errorCard.fresh_session')}
              </button>
            </div>
          </>
        )}
      </div>
    )
  }
  if (onFreshSession) {
    // The conversation is too big for the model: the fix is a fresh session
    // that carries a text recap of this chat. The prose (the backend's own
    // sentence) stays first; the hint says what the press keeps and drops, so
    // "fresh" does not read as "lose everything".
    // Once the reset landed the failure is over: the card drops its danger
    // colours so it reads as recovered, and the ready line becomes the body.
    const done = freshSession === 'done'
    const pending = freshSession === 'pending'
    return (
      <div
        className={`${done ? 'bg-bg-elevated ring-border' : 'bg-danger-subtle ring-danger/20'} ring-1 ring-inset forced-colors:border rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in`}
        data-testid="error-card"
        data-context-overflow="true"
        data-fresh-session={freshSession}
      >
        {/* The error sentence ends by telling the reader to start a fresh
            session, so once that is done it would ask for a step already
            taken: the recovered card shows only the ready line. */}
        {!done && (
          <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
            {withOriginLink(displayText)}
          </div>
        )}
        <div className={`text-[12px] leading-5 ${done ? 'text-text font-medium' : 'text-muted'}`} data-testid="error-card-fresh-session-hint" aria-live="polite">
          {done ? i18nT('pages.chat.errorCard.fresh_session_done') : i18nT('pages.chat.errorCard.fresh_session_hint')}
        </div>
        {!done && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onFreshSession}
              disabled={pending}
              {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.create_sessions')))}
              className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
              data-testid="error-card-fresh-session"
            >
              {pending
                ? <Loader2 size={12} className="lucide-inline shrink-0 animate-spin" aria-hidden="true" />
                : <MessageSquarePlus size={12} className="lucide-inline shrink-0" aria-hidden="true" />}
              {i18nT('pages.chat.errorCard.fresh_session')}
            </button>
          </div>
        )}
      </div>
    )
  }
  const unentitledActions = onPickModel || onOpenDefaultModel
  // Name only the affordance THIS surface lacks: a pane has neither, an
  // embed/popout has the picker but not the settings route. Saying "the
  // picker is elsewhere" beside a live picker button misleads.
  const elsewhereKey = !unentitledElsewhere
    ? null
    : !onPickModel && !onOpenDefaultModel
      ? 'pages.chat.errorCard.elsewhere_hint'
      : onPickModel && !onOpenDefaultModel
        ? 'pages.chat.errorCard.elsewhere_settings_hint'
        : null
  const elsewhere = elsewhereKey !== null
  if (unentitledActions) {
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {withOriginLink(displayText)}
        </div>
        {onPickModel && onOpenDefaultModel && (
          // Both actions are needed, and a primary/secondary pair reads as
          // pick-one. Say the dependency on the card itself, not in a tooltip,
          // and quote the two button labels so the pair cannot read as the
          // same action twice.
          <div className="text-[12px] leading-5 text-muted" data-testid="error-card-both-hint">
            {i18nT('pages.chat.errorCard.both_hint', {
              pick: i18nT('pages.chat.errorCard.pick_model'),
              default: i18nT('pages.chat.errorCard.default_model'),
            })}
          </div>
        )}
        {elsewhere && (
          <div className="text-[12px] leading-5 text-muted" data-testid="error-card-elsewhere-hint">
            {i18nT(elsewhereKey!)}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {onPickModel && (
            <button
              type="button"
              onClick={onPickModel}
              className={`${ACTION_BTN} bg-accent text-accent-fg hover:bg-accent-hover`}
              title={i18nT('pages.chat.errorCard.pick_model_hint')}
              data-testid="error-card-pick-model"
            >
              <SlidersHorizontal size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              {i18nT('pages.chat.errorCard.pick_model')}
            </button>
          )}
          {onOpenDefaultModel && (
            <button
              type="button"
              onClick={onOpenDefaultModel}
              className={`${ACTION_BTN} bg-transparent text-text ring-1 ring-inset ring-border hover:bg-bg-elevated`}
              title={i18nT('pages.chat.errorCard.default_model_hint')}
              data-testid="error-card-default-model"
            >
              <Settings size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              {i18nT('pages.chat.errorCard.default_model')}
            </button>
          )}
        </div>
      </div>
    )
  }
  const toolLimitsIds = toolLimitsHarnessIds(meta)
  if (onOpenToolLimits || toolLimitsIds.length) {
    const toolLimitsMember = String((meta as { member?: unknown } | undefined)?.member ?? '')
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
        data-tool-limits="true"
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {toolLimitsIds.length ? <ToolLimitsText ids={toolLimitsIds} meta={meta} fallback={displayText} /> : withOriginLink(displayText)}
        </div>
        {onOpenToolLimits && (
          <div className="flex flex-wrap items-center gap-2">
            <Btn primary type="button" onClick={onOpenToolLimits} className={`${ACTION_BTN} max-w-full`} data-testid={toolLimitsMember ? 'error-card-open-bot' : 'error-card-open-agent-harness'}>
              <Settings size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              <span className="min-w-0 [overflow-wrap:anywhere]" data-testid={toolLimitsMember ? 'error-card-open-bot-label' : 'error-card-open-agent-harness-label'}>
                {toolLimitsMember ? <OpenBotLabel member={toolLimitsMember} /> : i18nT('pages.chat.errorCard.agent_harness')}
              </span>
            </Btn>
          </div>
        )}
      </div>
    )
  }
  if (onOpenTurnLimit || turnLimitSlot) {
    const secondaryBtn = `${ACTION_BTN} bg-transparent text-text ring-1 ring-inset ring-border hover:bg-bg-elevated`
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
        data-turn-timeout="true"
        data-continuable={onContinue ? 'true' : undefined}
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {withOriginLink(displayText)}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {resumeButton}
          {/* One limit control beside Resume: with a known session it is a
              menu holding this session's limit and the Settings link;
              without one, the Settings link alone. */}
          {turnLimitSlot ? (
            <SessionTurnLimitButton slotKey={turnLimitSlot} className={secondaryBtn} onOpenSettings={onOpenTurnLimit} />
          ) : (
            <button
              type="button"
              onClick={onOpenTurnLimit}
              className={secondaryBtn}
              title={i18nT('pages.chat.errorCard.turn_limit_hint')}
              data-testid="error-card-turn-limit"
            >
              <Settings size={12} className="lucide-inline shrink-0" aria-hidden="true" />
              {i18nT('pages.chat.errorCard.turn_limit')}
            </button>
          )}
        </div>
      </div>
    )
  }
  if (installRemovedRestart && onRestartGateway && !onContinue) {
    // The install this gateway runs from was removed and a restart from it can
    // run: one sentence names the press, quoting the button's own label.
    return (
      <RestartGatewayCard
        displayText={i18nT('pages.chat.gatewayNotice.install_removed_press', {
          button: i18nT('pages.settings.aboutPanel.restart_gateway'),
        })}
        onRestartGateway={onRestartGateway}
        installRemoved
      />
    )
  }
  if (sessionStartRepeat && onRestartGateway && !onContinue) {
    // The same start failed twice and this surface can drive the gateway: the
    // remedy is a press on the card, not a trip to a terminal. The backend's
    // own sentence (with its diagnostic) stays first.
    return (
      <RestartGatewayCard
        displayText={displayText}
        onRestartGateway={onRestartGateway}
      />
    )
  }
  const limitAt = limitContinueSlot ? limitResetAt(meta) : undefined
  const limitIso = limitContinueSlot ? limitResetIso(meta) : undefined
  // A wait the gateway still holds keeps its Cancel on a card that offers none.
  const limitHeld = limitContinueSlot && limitAt !== undefined && limitIso !== undefined
    ? <LimitContinueRow slot={limitContinueSlot} resetAt={limitIso} time={fmtDateTime(limitAt)} offer={false} />
    : null
  if (!onContinue) {
    return (
      <div
        className="bg-danger-subtle text-danger-text text-[13px] leading-5 px-3 py-2 rounded-md ring-1 ring-inset forced-colors:border ring-danger/15 self-center animate-scale-in"
        data-testid="error-card"
        style={{ overflowWrap: 'anywhere' }}
      >
        {withOriginLink(displayText)}
        <LimitResetLine meta={meta} />
        {attempts && <RunAttempts attempts={attempts} disclosureKey={disclosureKey} />}
        {limitHeld}
        {elsewhere && (
          <div className="text-[12px] leading-5 text-muted mt-1" data-testid="error-card-elsewhere-hint">
            {i18nT(elsewhereKey!)}
          </div>
        )}
        {sessionStartRepeat && (
          // The same start failed twice; a third Resume would only fail the
          // same way, so the button is gone and this line is the card's ONLY
          // remaining next step. It therefore renders at body weight in the
          // card's own colour, not as a muted footnote, and the command is a
          // code chip with a copy control. This branch is the fallback for a
          // surface with no restart action (embed, popout): the terminal is
          // the next step there.
          <div className="text-[13px] leading-5 mt-1" data-testid="error-card-session-start-repeat-hint">
            {restartHint()}
          </div>
        )}
        {signInCheckNotice}
      </div>
    )
  }
  if (limitContinueSlot && limitAt !== undefined && limitIso !== undefined && limitAt > Date.now()) {
    return (
      <div
        className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
        data-testid="error-card"
        data-continuable="true"
      >
        <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
          {withOriginLink(displayText)}
          <LimitResetLine meta={meta} />
        </div>
        <LimitContinueRow slot={limitContinueSlot} resetAt={limitIso} time={fmtDateTime(limitAt)}>
          {resumeButton}
        </LimitContinueRow>
      </div>
    )
  }
  return (
    <div
      className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex items-center gap-3 animate-scale-in"
      data-testid="error-card"
      data-continuable="true"
    >
      <div className="text-danger text-[13px] leading-5 flex-1 min-w-0" style={{ overflowWrap: 'anywhere' }}>
        {withOriginLink(displayText)}
        <LimitResetLine meta={meta} />
        {attempts && <RunAttempts attempts={attempts} disclosureKey={disclosureKey} />}
        {limitHeld}
      </div>
      {resumeButton}
    </div>
  )
})
