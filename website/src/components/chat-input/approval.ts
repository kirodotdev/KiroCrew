import { createElement, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Trans } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { shallowEqual } from 'react-redux'
import { useAppSelector, type useAppDispatch, type RootState } from '../../store'
import { slotRowByKey } from '../../store/slotIndex'
import { dashboardSessionKey } from '../../hooks/useSessionControls'
import { pendingQuestionFor, resolveApprovalRow, resolveShownApprovalRow, openActivityToTool, openActivityToTab, selectSlotApprovalOf, selectSlotMessages, selectSlotOpenApprovalCount, selectSlotPendingApproval, selectSlotPendingSpawnApprovals, selectSlotSubagents, isSpawnApprovalGone, markSubagentApproving, markSubagentApprovalGone, reconcileGoneSubagent, sseSubagentDone } from '../../store/chatSlice'
import { useToolPillVisible } from '../../store/toolPillRegistry'
import { api } from '../../api/client'
import { isNotFoundError, isTerminalApprovalRefusal, noPendingApprovalError } from '../../api/apiError'
import { safeSetItem, safeGetItem } from '../../utils/safeStorage'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { useSimplifiedToolNames } from '../../hooks/useSimplifiedToolNames'
import { useLanguage } from '../../i18n/LanguageProvider'
import { pickToolLabel } from '../../utils/toolLabel'
import { deriveToolCallTitle } from '../../utils/toolCallTitle'
import { UNVERIFIED, computerCallTitle } from '../../pages/desktop-agent/desktopAgentSteps'
import { toApiDecision } from '../../utils/approvalDecision'
import { alreadyResolvedDecision, decisionVerdict, mintResponseId, resolvedByLine, settledElsewhereLine, settledNoticeKind } from './sharedDecision'
import { truncateCommandLabel } from '../../utils/trustPatterns'
import { permissionRowTarget } from '../../types/approvalTarget'
import { APPROVAL_MODE_ADJUSTED_LS_KEY } from '../ApprovalModePicker'
import type { ApprovalTarget, CoordinatorApprovalTarget, SubagentActivity } from '../../types'
import type { DenyOverrideOnly } from '../DenyOverrideDropdown'
import { i18nT } from '../../i18n/t'
import { usePaneOnline } from '../../lib/offlineReading'
import { fmtTime } from '../../i18n/format'
import { crewRootOf, mateRootOf } from '../../lib/crewMode'
import { useTeamAttribution, useViewerIds } from '../../hooks/sharedCrew/useSharedCrew'
import { useResolvedElsewhere } from './useResolvedElsewhere'
import { useRaisedBy } from '../../pages/chat/shared-crew/useRaisedBy'
import { REJECT_APPROVAL_EVENT } from '../../pages/chat/composerFocus'
import { refusalText } from '../../utils/toolGrantRefusal'
import { pickRefusalNotice } from '../../utils/slotApprovalMode'
import { saveRejectionLesson, type LessonOutcome } from '../../utils/rejectionLesson'
import { spawnHoldReason, spawnPromptLabel } from '../../utils/spawnApprovalText'
import { stripToolCallLead } from '../../lib/toolRowContract'
import { COMMAND_WRAP } from './commandWrap'
import { asNamed, sessionAllowLabel } from './sessionAllow'
import { CommandFamily } from './commandFamily'
import { attachUserScrollIntent } from '../../utils/searchScroll'
import { showInvisible } from '../../utils/invisibleText'

/* The slot's approval chrome as state: the pending tool approval (its
   decision submit, the approval-mode discovery hint and nudge, the ghost
   pill mirror, the failure notice) and the pending sub-agent spawns. The
   composer renders the bar; `SpawnApprovalCard` renders the spawns. */

type AppDispatch = ReturnType<typeof useAppDispatch>
// One-shot decisions sent through `api.decideApproval` are
// mapped by the shared `toApiDecision` (utils/approvalDecision.ts), which is
// fail-closed and is the only place that mapping is spelled — see that module
// for why a local ternary here cannot be caught by any downstream guard (#5400,
// #5434, #5486). The Trust affordances are withheld from this path at their
// render sites (`approvalTrustGrantable`); a trust verb that reaches the mapping
// anyway is rejected rather than silently upgraded.

/** Approval sources that run unattended, with no human bound to the chat the
 *  card renders in. Session-scoped Trust is meaningless for these (see
 *  `approvalIsUnattended`), so the Trust controls are withheld and only
 *  Allow once / Reject are offered. Kept in sync with the backend's
 *  `_BACKGROUND_APPROVAL_SOURCES` minus `autonudge`, which does run in-session. */
const TRUST_DECISIONS = ['trust_command', 'trust_base', 'trust', 'trust_reads', 'always_allow_tool']

export const UNATTENDED_APPROVAL_SOURCES = new Set(['cron', 'heartbeat', 'taskrunner'])

/** B2 nudge: after this many manual one-shot approvals in one slot while the
 *  mode is still `normal`, offer the approval-mode picker once. Three is the
 *  point where repeated prompting reads as friction rather than safety. */
const APPROVAL_NUDGE_THRESHOLD = 3

// Pending-approval selection is slot-aware — see selectSlotPendingApproval
// in chatSlice: each grid pane's approval bar reflects ITS slot.

/** Stable empty result for suppressed spawn-approval reads — a fresh [] per render would churn every dependent memo. */
const EMPTY_SPAWN_APPROVALS: ReturnType<typeof selectSlotPendingSpawnApprovals> = []

export const approvalBtnClass = 'inline-flex items-center gap-1 px-2 py-1 rounded-md bg-[color-mix(in_srgb,var(--warn)_12%,transparent)] border border-border text-text text-[12px] cursor-pointer font-body hover:bg-[color-mix(in_srgb,var(--warn)_25%,transparent)] hover:text-text hover:border-border-strong transition-colors disabled:opacity-50'

/** The one line shown once a decision made in this tab lands, or null for a
 *  decision with no line here: a security-rule override (it has its own
 *  surface) and Always allow this tool.
 *
 *  `decision` is what the server was asked for, not what was clicked. `kind`
 *  picks the strip (`granted` wears the Approved pill, `rejected` the Rejected
 *  one). `standing` is true for a grant that outlives the call. The timed lines
 *  are the two the bar already had; the command is always the `<mono/>` chip's
 *  child, never a `values` entry, since `<Trans>` parses its values as markup.
 *  Only a native request's Reject all refuses the rest of its batch: the
 *  coordinator refuses the one request it was asked about. A site grant
 *  (`siteClass`) names the host and what it covers there, since a read grant
 *  does not cover acting on the host. */
function decisionReceipt(decision: string, origin: string | undefined, ttlSeconds: number | undefined, fullCommand: string, baseCommand: string, siteClass: '' | 'read' | 'act'): { kind: 'granted' | 'rejected'; standing: boolean; line: ReactNode } | null {
  const commandLine = (i18nKey: string, values?: Record<string, string>) => createElement(Trans, {
    i18nKey, values,
    components: { mono: createElement('span', { className: `bg-bg-elevated px-1.5 py-0.5 rounded font-mono ${COMMAND_WRAP} border border-border` }, showInvisible(truncateCommandLabel(fullCommand, 80))) },
  })
  const time = ttlSeconds !== undefined ? fmtTime(Date.now() + ttlSeconds * 1000) : ''
  // The family as the Trust menu's family row prints it (each name in mono,
  // or-joined, no quotes), so the receipt names it the same way the row did.
  const baseLine = (i18nKey: string, values?: Record<string, string>) => createElement(Trans, {
    i18nKey, values,
    components: { mono: createElement('span', null, createElement(CommandFamily, { baseCommand })) },
  })
  switch (decision) {
    case 'approved':
      return { kind: 'granted', standing: false, line: i18nT('components.chatInput.receipt_allowed_once') }
    case 'trust_command':
      // A site grant has no lifetime: the server refuses one with a ttl.
      if (siteClass) return { kind: 'granted', standing: true, line: commandLine(siteClass === 'read'
        ? 'components.chatInput.receipt_trusted_site_read_session'
        : 'components.chatInput.receipt_trusted_site_act_session') }
      return { kind: 'granted', standing: true, line: time
        ? commandLine('components.chatInput.trusted_command_until', { time })
        : commandLine('components.chatInput.receipt_trusted_command_session') }
    case 'trust_base':
      return { kind: 'granted', standing: true, line: time
        ? baseLine('components.chatInput.trusted_base_until', { time })
        : baseLine('components.chatInput.receipt_trusted_base_session') }
    case 'trust_reads':
      return { kind: 'granted', standing: true, line: i18nT('components.chatInput.receipt_trusted_reads') }
    case 'trust':
      return { kind: 'granted', standing: true, line: i18nT('components.chatInput.receipt_trusted_all') }
    case 'rejected_once':
      return { kind: 'rejected', standing: false, line: i18nT('components.chatInput.receipt_rejected_once') }
    case 'rejected':
      return { kind: 'rejected', standing: false, line: i18nT(origin === 'native'
        ? 'components.chatInput.receipt_rejected_all'
        : 'components.chatInput.receipt_rejected_once') }
    default:
      return null
  }
}

/** A rejection's line once its Remember this lesson was saved: the same
 *  verdict, saying the reason is kept. Only the slot route carries a reason, so
 *  a Reject all here is a native one. */
function lessonReceipt(receipt: { kind: 'granted' | 'rejected'; standing: boolean; line: ReactNode }, decision: string) {
  return { ...receipt, line: i18nT(decision === 'rejected'
    ? 'components.chatInput.receipt_rejected_all_remembered'
    : 'components.chatInput.receipt_rejected_once_remembered') }
}

/** One request's key: its approval id and the row it was shown on, and for a
 *  coordinator request, which has no row, the instance minted for it (the
 *  identity `approvalTargetKey` uses). The card's status pill and the receipt
 *  for that request share a layout id built on it, and the card's per-request
 *  parts are keyed on it. */
export const approvalRequestKey = (id: string | null | undefined, mid: string | undefined, instance?: string) => `${id ?? ''}:${mid ?? ''}${instance ? `:${instance}` : ''}`

/** The card's one filled control (Allow once). A sibling of `approvalBtnClass`
 *  so the two share geometry and only the fill ranks them. Disabled (a cramped
 *  card, a decision in flight), it drops the fill for an outline in the text
 *  colour at the same half opacity as the held Trust beside it, so it reads as
 *  held too: a dimmed accent fill still read as live. */
export const approvalPrimaryBtnClass = 'inline-flex items-center justify-center gap-1 px-3 py-1 rounded-md bg-accent border border-transparent text-accent-fg text-[12px] font-medium cursor-pointer font-body hover:bg-accent-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:bg-transparent disabled:border-border disabled:text-text disabled:font-normal'

/** The transcript scroller of the pane `el` sits in: the first `.chat-container`
 *  under the nearest ancestor that holds one (the composer dock is its sibling). */
function paneTranscript(el: HTMLElement | null): HTMLElement | null {
  for (let n = el?.parentElement ?? null; n && n !== document.body; n = n.parentElement) {
    const scroller = n.querySelector<HTMLElement>('.chat-container')
    if (scroller) return scroller
  }
  return null
}

/** Whether folding the composer can move `scroller`'s rows: giving back the
 *  dock's room only drops them while the transcript sits within that room (its
 *  bottom padding) of its bottom. Scrolled further up, nothing moves. */
function foldMovesRows(scroller: HTMLElement): boolean {
  const room = parseFloat(getComputedStyle(scroller).paddingBottom) || 0
  return scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop <= room
}

/** What a card prints of a call's input beside *shown*, the command it already
 *  shows whole. A shell call's command is then not printed again; whatever else
 *  the call carries (a working directory, a timeout) is, since it changes what
 *  the command does. Any other input (a tool's arguments, a command the gateway
 *  could not give a grantable form) is shown as the transcript shows it. */
export function callPayload(isShell: boolean, shown: string, input: string): string {
  if (!isShell || !shown) return input
  // Input the card cannot split shows as it came, unless it is only the command.
  const whole = input.trim() === shown.trim() ? '' : input
  try {
    const parsed: unknown = JSON.parse(input)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return whole
    // Only the `command` field, the one the gateway reads the command from,
    // is dropped, and only when it is the string shown. Every other field
    // stays, even one whose value happens to equal the command (a `cwd` of
    // `make` beside `make`): it changes what the command does.
    const rest = Object.entries(parsed).filter(([key, value]) => !(key === 'command' && typeof value === 'string' && value.trim() === shown.trim()))
    return rest.length > 0 ? JSON.stringify(Object.fromEntries(rest)) : ''
  } catch {
    // Not JSON: shown as it came, unless it is only the command.
    return whole
  }
}

export function useToolApproval({ slotId, slotApprovalChrome, approvalMode, dispatch, noticeWaits = false, only, tell }: {
  slotId: string | null
  slotApprovalChrome: boolean
  approvalMode?: string
  dispatch: AppDispatch
  /** Nothing on screen can show the notice, so its eight seconds wait. */
  noticeWaits?: boolean
  /** The one request to hold, when it is not simply the oldest open one. */
  only?: ApprovalTarget
  /** For a card that can be gone when its answer ends: what would be the notice here is told to this instead, and
   *  stays out of here when it says true. `lesson`: the rejection stands and its lesson was not saved. `answer`: the
   *  answer was not taken. Called even after the card is closed. */
  tell?: (message: string, about: 'lesson' | 'answer') => boolean
}) {
  const qc = useQueryClient()
  const paneOnline = usePaneOnline()
  const shownRow = (s: RootState) => (slotId && only ? selectSlotApprovalOf(s, slotId, only) : selectSlotPendingApproval(s, slotId))
  const pendingApprovalRaw = useAppSelector(shownRow, shallowEqual)
  // Suppressed at the READ so every consumer (bar, ghost, pill, rounded-corner
  // class) follows one judgment instead of each render site re-deciding.
  const pendingApproval = slotApprovalChrome ? pendingApprovalRaw : null
  // Where the bar's row sits, so a refusal of a row that names no request
  // settles that row and no other (resolveShownApprovalRow).
  const pendingApprovalIndex = useAppSelector(s => {
    const shown = shownRow(s)
    return shown ? (slotId ? selectSlotMessages(s, slotId) : s.chat.messages).indexOf(shown) : -1
  })
  // Whether the chat's own row above the card says why the safety check flagged the call: a
  // page can start at the card, or below it.
  const safetyReasonInChat = useAppSelector(s => {
    const reason = pendingApproval?.meta?.safety_flag_reason
    return typeof reason === 'string' && !!reason && (slotId ? selectSlotMessages(s, slotId) : s.chat.messages)
      .some((m, at) => at < pendingApprovalIndex && m.role === 'system' && m.content.endsWith(reason))
  })
  const hasApproval = !!pendingApproval
  const openApprovalCount = useAppSelector(s => selectSlotOpenApprovalCount(s, slotId))
  const [approvalSubmitting, setApprovalSubmitting] = useState(false)
  /** How the last answer sent from here ended its request: the gateway took it (a lesson may still
   *  have failed), or the request was over before it. Empty while it may still wait. */
  const [approvalEnd, setApprovalEnd] = useState<'' | 'taken' | 'over'>('')
  // A2: bumping this opens the footer ApprovalModePicker with a spotlight
  // ring, so the approval bar's hint lands the user on the real control.
  const [approvalPickerSignal, setApprovalPickerSignal] = useState(0)
  // A1: the hint retires once the user has ever adjusted the mode themselves.
  // Read per approval arrival (cheap), not once per mount, so adjusting the
  // mode hides the hint on the very next approval without a reload.
  const approvalModeAdjusted = !!pendingApproval && !!safeGetItem(APPROVAL_MODE_ADJUSTED_LS_KEY)
  // B2: per-slot manual one-shot approval tally for this dashboard session.
  // In-memory by design — "3 approvals in one sitting" is the annoyance
  // signal; persisting it would fire the nudge on stale history.
  const approvalCountsRef = useRef<Record<string, number>>({})
  const [approvalNudgeSlot, setApprovalNudgeSlot] = useState<string | null>(null)
  // A lost race names who answered only in a Crew with other people in it;
  // alone, it still says the request was already settled.
  const teamAttribution = useTeamAttribution()
  const viewerIds = useViewerIds(teamAttribution)
  // Not while any approval card is open: this chat's own, a sub-agent start's, or
  // that of a worker of this conductor or Bot. Each sits above the composer, and on a
  // phone the callout covers its buttons. It shows once they are answered, unless
  // the person found the mode picker or left Normal meanwhile.
  const otherCardShown = useAppSelector(s => !!slotId && (
    selectSlotPendingSpawnApprovals(s, slotId).length > 0
    || s.dashboard.slots.some(r => (crewRootOf(r) === slotId || mateRootOf(r) === slotId) && r.pending_approval)))
  const approvalNudgeActive = !!approvalNudgeSlot && approvalNudgeSlot === slotId
    && approvalMode === 'normal' && !hasApproval && !otherCardShown && !safeGetItem(APPROVAL_MODE_ADJUSTED_LS_KEY)
  // Permanent dismissal (buttons / menu open): the callout has delivered its
  // lesson, so the A1 hint retires with it — otherwise a "Got it" user keeps
  // seeing "Tired of confirming every step?" on every later approval.
  const dismissApprovalNudge = useCallback(() => {
    setApprovalNudgeSlot(null)
    // One flag carries both retirements: the adjusted/discovery flag already
    // suppresses the hint AND gates the nudge, so a separate dismissed flag
    // would only ever be written alongside it — dead state.
    safeSetItem(APPROVAL_MODE_ADJUSTED_LS_KEY, '1')
  }, [])
  // Session-scoped hide (Escape): a reflexive Escape aimed at the composer
  // must not spend the one-time callout unseen; it may re-fire on a later
  // approval in this sitting.
  const hideApprovalNudge = useCallback(() => setApprovalNudgeSlot(null), [])
  // Non-null while the last approval decision failed. Rendered as a one-line
  // strip under the composer; auto-clears so it cannot become permanent chrome.
  const [approvalNotice, setApprovalNotice] = useState<ReactNode>(null)
  // The same notice slot carries two different things: STATUS about an
  // approval that expired (nothing failed on our side) and a FAILED decision
  // submit (a rejected request). Only the latter is an error surface.
  const [approvalNoticeKind, setApprovalNoticeKind] = useState<'status' | 'settled' | 'error' | 'granted' | 'rejected'>('status')
  /** Which request the current receipt answers (`approvalRequestKey`), and the
   *  slot it was made in: the receipt shows only over that slot's composer, so a
   *  session switch drops it in the same render rather than one late. */
  const [approvalReceiptKey, setApprovalReceiptKey] = useState('')
  const [approvalReceiptSlot, setApprovalReceiptSlot] = useState<string | null>(null)

  const activeSlot = slotId
  // The session this chat's turns run on: its linked channel session, else
  // `dashboard:<slot>`. A Bot's store is bound under that key, so a lesson sent as
  // the bare slot would land in the Crew store.
  const lessonSessionKey = useAppSelector(s => slotRowByKey(s.dashboard.slots, slotId)?.linked_session_key) || dashboardSessionKey(slotId)
  // Someone else settled the card this tab was showing: say how it ended, once.
  // The line belongs to the card it resolved, so the next card, or another
  // session, clears it.
  const approvalMeta = pendingApproval?.meta as Record<string, unknown> | undefined
  const approvalId = approvalMeta?.approval_id as string | undefined
  const askId = useAppSelector(s => (slotId ? pendingQuestionFor(s.chat.pendingQuestions, slotId)?.ask_id : undefined))
  const resolvedLine = useRef<ReactNode>('')
  const markSettled = useResolvedElsewhere(slotId, teamAttribution, viewerIds, [approvalId, askId].filter((id): id is string => !!id), (line, decision) => {
    resolvedLine.current = line
    setApprovalNoticeKind(settledNoticeKind(decision))
    setApprovalNotice(line)
  })
  const clearResolvedLine = useCallback(() => {
    const line = resolvedLine.current
    resolvedLine.current = ''
    if (line) setApprovalNotice(current => (current === line ? null : current))
  }, [])
  useEffect(() => clearResolvedLine, [slotId, clearResolvedLine])
  // A standing grant's line outlasts the next card, but never the session it
  // was made in: one composer serves whichever session is active, and "trusted
  // all tools for this session" over another session's composer would name the
  // wrong session. The ref also tells a decision that lands after a switch.
  const grantLine = useRef<ReactNode>('')
  const shownSlot = useRef(slotId)
  shownSlot.current = slotId
  useEffect(() => () => {
    const line = grantLine.current
    grantLine.current = ''
    if (line) setApprovalNotice(current => (current === line ? null : current))
  }, [slotId])
  // A pending card says whose turn raised it when that is someone else.
  const approvalRaisedBy = useRaisedBy(slotId, approvalId ? id => id.endsWith(`:${approvalId}`) : null)
  /** The request this card shows (types/approvalTarget). Every decide is
   *  bound to it: the id recurs, and a chat runner's id can collide with a
   *  coordinator one. */
  const approvalTarget = useMemo(() => permissionRowTarget(approvalMeta, slotId), [approvalMeta, slotId])
  const approvalMid = typeof approvalMeta?.mid === 'string' ? approvalMeta.mid : undefined
  /** The request the card shows now. A one-shot receipt belongs to the card it
   *  answered: when this tab's own resolve frame has already moved the card to
   *  the next request before the reply lands, that receipt is not shown. */
  const approvalKey = approvalRequestKey(approvalId, approvalMid, approvalTarget?.origin === 'coordinator' ? approvalTarget.instance : undefined)
  const shownRequest = useRef('')
  shownRequest.current = pendingApproval ? approvalKey : ''
  // Only a card this tab has not shown before clears it; a card still on screen
  // beside the settled one must not. A card is its request (`approvalKey`), not
  // its id alone: a native and a coordinator row can share an `approval_id`,
  // and the one promoted when the other is answered is a new card.
  const shownCards = useRef(new Set<string>())
  useEffect(() => {
    const now = [pendingApproval && approvalId ? approvalKey : undefined, askId].filter((id): id is string => !!id)
    if (now.some(id => !shownCards.current.has(id))) clearResolvedLine()
    shownCards.current = new Set(now)
  }, [pendingApproval, approvalId, approvalKey, askId, clearResolvedLine])
  const approvalToolInput = (approvalMeta?.tool_input as string) || ''
  const approvalIsReadOnly = !!(approvalMeta?.is_read_only)
  // `shown_command` is the same text on a card whose exact command cannot be granted.
  const approvalFullCommand = (approvalMeta?.full_command as string) || (approvalMeta?.shown_command as string) || ''
  const approvalBaseCommand = (approvalMeta?.base_command as string) || ''
  const approvalIsShell = approvalMeta?.is_shell === '1'
  // Command-scoped trust is offered only when the gateway proved a canonical,
  // unredacted scope.  The title/input preview are presentation data and must
  // never be promoted into grant authority by a frontend fallback.
  const approvalTrustCommandGrantable = approvalMeta?.trust_command_grantable === '1'
  const approvalTrustBaseGrantable = approvalMeta?.trust_base_grantable === '1'
  /** Set when the command-scoped grant is a browser SITE grant: `full_command`
   *  is then a host, and this says whether the grant covers reading its pages
   *  (`read`) or acting on them too (`act`). Server word only. */
  const browserTrustClass = approvalMeta?.browser_trust_class
  const approvalBrowserTrustClass: '' | 'read' | 'act' = browserTrustClass === 'read' || browserTrustClass === 'act'
    ? browserTrustClass : ''
  /** Server proof that the SESSION-wide grant ("trust all tools") can be
   *  recorded for this card. Read separately from the command-scoped bit above
   *  because the session grant names no command: it auto-approves whatever this
   *  slot asks for next. Reusing the command bit for it hid the whole menu
   *  whenever the transport redacted or could not canonicalize the command, so
   *  a card that could still take a session grant offered allow-once and reject
   *  alone. */
  const approvalTrustAllGrantable = approvalMeta?.trust_grantable === '1'
  /** "Always allow this tool": the verified `@server/tool` the server says this
   *  card may grant for good, or the code saying why not. Server facts only. */
  const approvalAlwaysAllowRef = approvalMeta?.always_allow_tool_grantable === '1' && typeof approvalMeta?.always_allow_tool_ref === 'string'
    ? approvalMeta.always_allow_tool_ref : ''
  const approvalAlwaysAllowRefusal = refusalText(typeof approvalMeta?.always_allow_tool_refusal === 'string' ? approvalMeta.always_allow_tool_refusal : '')
  /** Server word that a reason typed with a rejection reaches the model (the
   *  backend reads one). Without it the reject menu asks for none. */
  const approvalTakesReason = approvalMeta?.rejection_reason_accepted === '1'
  /** The job-wake hold that kept this chat's Trust or YOLO off the call, or empty. */
  const approvalModeSetAside = typeof approvalMeta?.mode_set_aside === 'string' ? approvalMeta.mode_set_aside : ''
  /** Set when the card is a security-rule override (the server refused the
   *  command by this rule): the bar offers the override scopes and a reject,
   *  and no Allow once / Trust, which the server would read as a refusal. */
  const approvalDenyRule = typeof approvalMeta?.deny_override_rule === 'string' ? approvalMeta.deny_override_rule : ''
  /** The plain sentence on what that rule blocks, when the server knows one. */
  const approvalDenyDetail = typeof approvalMeta?.deny_override_detail === 'string' ? approvalMeta.deny_override_detail : ''
  /** The rule's family slug, which picks the card's one plain-language line on
   *  what the rule protects; empty for a rule no family covers. */
  const approvalDenyFamily = typeof approvalMeta?.deny_override_family === 'string' ? approvalMeta.deny_override_family : ''
  /** The refused command itself, redacted as the label is, shown on the card so
   *  the person reads what an allow would run. */
  const approvalDenyCommand = typeof approvalMeta?.deny_override_command === 'string' ? approvalMeta.deny_override_command : ''
  /** Why that command cannot be undone, when it is one of the high-risk rows. */
  const approvalDenyIrreversible = typeof approvalMeta?.deny_override_irreversible === 'string' ? approvalMeta.deny_override_irreversible : ''
  /** The one answer the server takes for this override: its kind for the rest of the
   *  session, with every scope that covers (Trust, `sessionLabel`), or this one call (a
   *  rule held for a person). Empty offers both. */
  const approvalDenySession = typeof approvalMeta?.deny_override_session_only === 'string' ? approvalMeta.deny_override_session_only : ''
  const approvalDenyOnly: DenyOverrideOnly | undefined = approvalDenySession ? 'session'
    : approvalMeta?.deny_override_once_only === '1' ? 'once' : undefined
  /** What a yes on this card covers for the rest of the session (see `allowLabel`). */
  const approvalSessionAllow = typeof approvalMeta?.session_allow === 'string' ? approvalMeta.session_allow : ''
  /** Set on a soft-confirm card (`security.soft_confirm`): the catalog row this
   *  cloud command that cannot be undone was held under, and its one-line reason.
   *  `approvalSoftConfirmAlways` is the server's word that this chat is the
   *  owner's own, so the card may offer Always allow. */
  const approvalSoftConfirm = typeof approvalMeta?.soft_confirm === 'string' ? approvalMeta.soft_confirm : ''
  const approvalSoftConfirmWhy = typeof approvalMeta?.soft_confirm_why === 'string' ? approvalMeta.soft_confirm_why : ''
  const approvalSoftConfirmAlways = !!approvalSoftConfirm && approvalMeta?.soft_confirm_always === '1'
  /** How Always allow's narrower tiers read on the owner's card: this exact
   *  command, and its root with any arguments (`aws s3 rb`). Empty when the
   *  server withheld them (a redacted command), so only the whole-rule tier shows. */
  const approvalSoftConfirmExact = approvalSoftConfirmAlways && typeof approvalMeta?.soft_confirm_exact === 'string' ? approvalMeta.soft_confirm_exact : ''
  const approvalSoftConfirmRoot = approvalSoftConfirmAlways && typeof approvalMeta?.soft_confirm_root === 'string' ? approvalMeta.soft_confirm_root : ''
  /** Every command the whole-rule tier covers, as Settings lists them. */
  const approvalSoftConfirmRule = approvalSoftConfirmAlways && typeof approvalMeta?.soft_confirm_rule === 'string' ? approvalMeta.soft_confirm_rule : ''
  /** Sources that run with no human attached to THIS conversation. Session
   *  trust means "auto-approve tools for this chat session", which is
   *  incoherent for an unattended job: the job is not this session, so the
   *  grant would widen this slot's own auto-approval surface while doing
   *  nothing for the job. `autonudge` is deliberately absent — a monitor loop
   *  runs *in* this session, so trusting it is meaningful. */
  const approvalSource = (approvalMeta?.source as string)
    // Persisted permission rows are rehydrated from content alone (chatSlice's
    // reconstruct path carries no `source`), so fall back to the `[source]`
    // prefix the card was written with rather than silently treating a
    // reloaded cron card as an ordinary in-session one.
    || stripToolCallLead(pendingApproval?.content).match(/^\[([a-z_]+)\]/)?.[1]
    || ''
  const approvalIsUnattended = UNATTENDED_APPROVAL_SOURCES.has(approvalSource)
  /** True when a standing Trust grant can actually be RECORDED for this card.
   *  FAIL-CLOSED: the Trust affordances are withheld unless this holds, because
   *  the only other resolve path is a one-shot `api.decideApproval`, which
   *  has no trust verb — offering Trust there claims a standing grant the
   *  backend never records (#5400, #5434, #5486).
   *  - `activeSlot`: `api.approveChatSlot` is slot-scoped, so with no slot the
   *    grant has nowhere to land and `handleApprovalAction` falls through to the
   *    one-shot endpoint.
   *  - `!approvalIsUnattended`: session trust is incoherent for a job that is
   *    not this session (see `approvalSource` above). */
  const approvalTrustGrantable = !!activeSlot && !approvalIsUnattended
    // A standing grant is recorded on the slot that raised the request, which
    // only a chat runner's own request has: a coordinator approval parked in
    // this chat is answered one-shot, by its own target.
    && approvalTarget?.origin === 'native'
  const simplified = useSimplifiedToolNames()
  const uiLang = useLanguage().resolved
  const approvalPromptRaw = stripToolCallLead(sanitizeLlmOutput(pendingApproval?.content || ''))
  /** A spawn's reason, drawn whole on its own line under the bar's label. */
  const approvalSpawnReason = approvalTarget?.origin === 'coordinator'
    ? spawnHoldReason(approvalTarget.id, approvalPromptRaw) : ''
  // The label names the task, as on a prompt with no reason.
  const approvalLabelRaw = approvalSpawnReason
    ? spawnPromptLabel(approvalTarget?.id, approvalPromptRaw) : approvalPromptRaw

  const approvalToolCallId = (approvalMeta?.tool_call_id as string) || null

  const approvalToolEntry = useAppSelector(s => {
    if (!approvalToolCallId) return null
    const log = slotId && slotId !== s.chat.activeSlot ? (s.chat.slotActivity[slotId]?.toolLog ?? []) : s.chat.toolLog
    const entry = log.findLast(e => e.type === 'tool' && e.tool_call_id === approvalToolCallId)
    return entry ? { purpose: entry.purpose || '', ts: entry.ts || 0 } : null
  }, shallowEqual)
  const approvalPurpose = approvalToolEntry?.purpose || ''
  // Display only (`engine_subagent_cards.approval_card_fields`): the task a KAS engine
  // sub-agent dispatch was given, and the sub-agent whose call this is. Neither is
  // read by a decide.
  const approvalSubagentTask = typeof approvalMeta?.subagent_task === 'string' ? approvalMeta.subagent_task.slice(0, 600) : ''
  const approvalAskedBySubagent = typeof approvalMeta?.asked_by_subagent === 'string' ? approvalMeta.asked_by_subagent.slice(0, 80) : ''
  const approvalTs = approvalToolEntry?.ts || 0

  // The same label rule as the tool pill (ToolCallLine): simplified mode shows
  // the purpose, else the argument-derived title; raw mode keeps the verbatim
  // title unless it is a stub. The permission meta carries `tool_kind` /
  // `is_shell` / `tool_name` / `mcp_server` for exactly this derivation, and the
  // verbatim command stays in the ghost pill's ToolDetails payload — the human vets
  // the bytes, the title only says what they do.
  const approvalDerived = deriveToolCallTitle({
    title: approvalLabelRaw,
    kind: (approvalMeta?.tool_kind as string) || '',
    rawInput: approvalMeta?.tool_input,
    isShell: approvalMeta?.is_shell === '1' || approvalMeta?.is_shell === true,
    toolName: (approvalMeta?.tool_name as string) || '',
    mcpServer: (approvalMeta?.mcp_server as string) || '',
  })
  /** A Computer Use call in plain words, which stand for its raw and its derived title; else ''.
   *  A command is never one, whatever it is called. */
  const named = (value: unknown) => (typeof value === 'string' ? value : '')
  const approvalStep = approvalIsShell ? '' : computerCallTitle({
    title: approvalLabelRaw, toolName: named(approvalMeta?.tool_name), mcpServer: named(approvalMeta?.mcp_server), rawInput: approvalMeta?.tool_input,
    control: named(approvalMeta?.computer_control), app: named(approvalMeta?.computer_app),
  })
  // The gateway's warning comes first, so then the call heads the card, not the agent's words.
  const ownWords = simplified && !approvalStep.includes(UNVERIFIED)
  const approvalLabel = pickToolLabel({ simplified: ownWords, purpose: approvalPurpose, rawLabel: approvalStep || approvalLabelRaw, derivedTitle: approvalStep || approvalDerived.title, uiLang })
  // The card's heading: with simplified tool names on, the agent's own
  // one-line description of the request when the approval carries one; with
  // them off, the tool label, as the transcript's row shows it. The description
  // is optional on the wire (the permission row's `tool_purpose`, else the tool
  // log entry's) and is withheld when its script is not the interface
  // language's, so the fallback is the label the bar has always shown. Nothing
  // is composed here: no description, no heading beyond that label.
  const approvalDescription = sanitizeLlmOutput(typeof approvalMeta?.tool_purpose === 'string' ? approvalMeta.tool_purpose : '') || approvalPurpose
  const approvalTitle = pickToolLabel({ simplified: ownWords, purpose: approvalDescription, rawLabel: approvalLabel, uiLang })
  /** With simplified names off, the heading is the tool label, so the agent's
   *  description, when it says something else, is a second line under it (as
   *  the bar's details line showed it before). Where the description is the heading, a
   *  Computer Use call is that second line. Display only. */
  const underHeading = ownWords ? approvalStep : approvalDescription
  const approvalPurposeLine = underHeading.trim() && underHeading.trim() !== approvalTitle.trim() ? underHeading : ''
  /** The MCP server the tool belongs to, from the gateway's trusted identity. */
  const approvalMcpServer = typeof approvalMeta?.mcp_server === 'string' ? approvalMeta.mcp_server : ''
  /** The tool's own name, from the same identity, else the gateway's title.
   *  The heading may be agent-written, so the card names the tool apart from it. */
  const approvalToolName = (typeof approvalMeta?.tool_name === 'string' && approvalMeta.tool_name) || approvalLabelRaw

  // Subscribe to the inline pill's viewport visibility. The card shows the
  // whole request either way; what changes is how it sits. While the
  // transcript's row for this call is in view, the card is fused to the
  // composer and offers the approval-mode hint. Once that row scrolls out of
  // view (`showGhost`), the card stands on its own (fully rounded) and offers
  // "Show in chat" to scroll back to the row. See src/store/toolPillRegistry.ts.
  const pillVisible = useToolPillVisible(approvalToolCallId)

  // Settle guard: when a new approval arrives, suppress the ghost for a brief
  // window so the Virtuoso list has time to mount the ToolCallLine and register
  // the pill. Without this, the ghost flashes for 1-2 frames then collapses
  // once the in-chat pill reports itself visible.
  const [ghostSettled, setGhostSettled] = useState(false)
  useEffect(() => {
    if (!approvalToolCallId) { setGhostSettled(false); return }
    setGhostSettled(false)
    const t = setTimeout(() => setGhostSettled(true), 150)
    return () => clearTimeout(t)
  }, [approvalToolCallId])

  // The ghost folds the composer away, and at the bottom of the transcript the
  // rows drop by the room that frees, which can bring the tool row into view on
  // its own. Hiding the ghost then would give the room back and lift the row out
  // of view again, every frame. So a ghost that shows while the fold can move the
  // rows is held (below, once the card's row is known) until the reader scrolls
  // this pane's transcript or presses "Show in chat"; from then on the row coming
  // into view hides it.
  const ghostWanted = !pillVisible && ghostSettled
  const [ghostHeld, setGhostHeld] = useState(false)

  // A first-use AWS card's text is the server's own (the account and role the
  // request resolved to), which no tool row shows: it is never folded away, so
  // the choices are not offered without it.
  // Whether the page holds the call's row: a card open for hours can be older than the page.
  const approvalRowLoaded = useAppSelector(s => !!approvalToolCallId
    && (slotId ? selectSlotMessages(s, slotId) : s.chat.messages).some(m => m.role === 'tool' && m.meta?.tool_call_id === approvalToolCallId))
  const approvalRowHidden = !!pendingApproval && (approvalMeta?.aws_first_use === '1' || ((ghostWanted || ghostHeld) && ghostSettled))
  // A card its turn does not wait for can stay open for hours, and the chat goes on
  // meanwhile: it never folds the composer away.
  const keepsComposer = approvalMeta?.outlives_turn === '1'
  const showGhost = approvalRowHidden && !keepsComposer
  const canShowInChat = approvalRowHidden && approvalRowLoaded

  // Auto-dismiss the failure notice. Bounded lifetime keeps a transient
  // backend hiccup from leaving a permanent banner over the composer. A receipt
  // says back the person's own answer, so it waits for nobody.
  const noticeHeld = noticeWaits && approvalNoticeKind !== 'granted' && approvalNoticeKind !== 'rejected'
  useEffect(() => {
    if (!approvalNotice || noticeHeld) return
    const t = setTimeout(() => setApprovalNotice(null), 8000)
    return () => clearTimeout(t)
  }, [approvalNotice, noticeHeld])
  // A failed spawn decision from the composer banner reports through this
  // same error surface, so the tool and spawn paths share one notice.
  const showApprovalError = useCallback((message: string) => {
    if (tell?.(message, 'answer')) return
    setApprovalNoticeKind('error')
    setApprovalNotice(message)
  }, [tell])
  // A spawn decide that found its approval gone: status, like the tool
  // path's 404 below.
  const showApprovalStatus = useCallback((message: string) => {
    setApprovalNoticeKind('status')
    setApprovalNotice(message)
  }, [])
  const showInChat = useCallback(() => {
    if (!approvalToolCallId) return
    setGhostHeld(false)
    dispatch(openActivityToTool(approvalToolCallId))
  }, [approvalToolCallId, dispatch])

  // `withReceipt` false: the decision's standing effect was recorded elsewhere
  // (a soft-confirm card's Always allow writes Settings first), so no line here
  // says what it was, as for Always allow this tool.
  // `lesson`: Remember this was ticked with the reason; saved for this chat once
  // the rejection has landed, and a refusal of it leaves the rejection standing.
  const handleApprovalAction = useCallback((decision: string, pattern?: string, ttlSeconds?: number, reason?: string, withReceipt = true, lesson?: string) => {
    // Every decision path (buttons, Reject and override menus, soft confirm)
    // comes through here: an embedded pane offline refuses them all.
    if (!approvalId || !paneOnline) return
    setApprovalSubmitting(true)
    setApprovalEnd('')
    setApprovalNotice(null)
    const responseId = mintResponseId()
    // A security-rule override is bound to the card row it was clicked on.
    const isDenyOverride = decision === 'deny_override_once' || decision === 'deny_override_session'
    const settle = (outcome: string) => {
      if (approvalTarget) dispatch(resolveApprovalRow({ target: approvalTarget, decision: outcome }))
      else if (pendingApprovalIndex >= 0) {
        const key = (approvalMeta?.clientTs as string | undefined) ?? pendingApproval?.ts
        dispatch(resolveShownApprovalRow({ slot: activeSlot, index: pendingApprovalIndex, key, id: approvalId, decision: outcome }))
      }
    }
    // What the server was actually asked for: a trust verb sent on behalf of an
    // unattended or coordinator request is downgraded to a one-shot allow below,
    // and the receipt names the decision that was made, not the one clicked.
    let effective = decision
    // What became of a Remember this lesson, set before `finish` when one was sent.
    let lessonOutcome: LessonOutcome | undefined
    const finish = () => {
      settle(decision)
      setApprovalEnd('taken')
      setApprovalSubmitting(false)
      // The card is gone the moment the decision lands, so one line says what
      // was decided: what a grant covers and when it ends, or that nothing
      // standing was recorded. A timed grant's time is the client's estimate
      // from the click: the server's deadline starts on receipt, so the grant
      // never ends before the time shown here.
      // A yes the server keeps for the session is not "Allowed once"; its button said so.
      const decided = withReceipt && !(effective === 'approved' && sessionAllowLabel(approvalSessionAllow)) ? decisionReceipt(effective, approvalTarget?.origin, effective === decision ? ttlSeconds : undefined, approvalFullCommand, approvalBaseCommand, approvalBrowserTrustClass) : null
      const receipt = decided && lessonOutcome?.saved ? lessonReceipt(decided, effective) : decided
      // Not shown when the composer has moved to another session since the
      // click: the line would sit over a session it says nothing about.
      const answered = approvalKey
      const movedOn = !!shownRequest.current && shownRequest.current !== answered
      if (lessonOutcome && !lessonOutcome.saved) {
        // A refused lesson is an error of its own, in the error notice; its
        // text says the rejection stands, so no receipt line repeats that.
        const lost = i18nT('components.chatInput.receipt_rejected_lesson_failed', { error: lessonOutcome.error })
        if (!tell?.(lost, 'lesson') && shownSlot.current === activeSlot) {
          setApprovalNoticeKind('error')
          setApprovalNotice(lost)
        }
      } else if (receipt && shownSlot.current === activeSlot && !(movedOn && !receipt.standing)) {
        setApprovalNoticeKind(receipt.kind)
        setApprovalReceiptKey(answered)
        setApprovalReceiptSlot(activeSlot)
        setApprovalNotice(receipt.line)
        // A one-shot answer's line belongs to the card it answered, so the next
        // card clears it, as it does a line about a card settled elsewhere. A
        // standing grant's line is not cleared by the next card: it stays for
        // the notice's usual 8 seconds, since it is the only place the grant's
        // end is stated once the card is gone.
        resolvedLine.current = receipt.standing ? '' : receipt.line
        grantLine.current = receipt.standing ? receipt.line : ''
      }
      // B2: tally manual one-shot approvals per slot. Only 'approved' counts —
      // a trust grant already reduces future prompts, and a rejection is not
      // approval fatigue. Fires once per dashboard install (localStorage
      // guard) and only while the slot still asks about everything (normal).
      if (decision === 'approved' && activeSlot && !approvalIsUnattended) {
        const n = (approvalCountsRef.current[activeSlot] || 0) + 1
        approvalCountsRef.current[activeSlot] = n
        if (
          n >= APPROVAL_NUDGE_THRESHOLD &&
          approvalMode === 'normal' &&
          !safeGetItem(APPROVAL_MODE_ADJUSTED_LS_KEY)
        ) {
          setApprovalNudgeSlot(activeSlot)
        }
      }
    }
    const fail = (err: unknown) => {
      setApprovalSubmitting(false)
      const say = (kind: Parameters<typeof setApprovalNoticeKind>[0], line: ReactNode) => {
        if (tell?.(String(line), 'answer')) return
        setApprovalNoticeKind(kind)
        setApprovalNotice(line)
      }
      // Another collaborator answered first: adopt their decision, say who.
      const settled = alreadyResolvedDecision(err)
      if (settled) {
        // It answered the request this tab clicked, not every row with that id.
        settle(decisionVerdict(settled))
        setApprovalEnd('over')
        markSettled(settled)
        resolvedLine.current = teamAttribution ? resolvedByLine(settled, viewerIds) : settledElsewhereLine(settled)
        say(settledNoticeKind(settled), resolvedLine.current)
        return
      }
      // A restart is still bringing chats back: the card stays, the mode is unchanged.
      const refused = err as { status?: unknown; body?: unknown } | null
      if (refused?.status === 409 && typeof refused.body === 'string') {
        let code = ''
        try { code = JSON.parse(refused.body || '{}')?.code ?? '' } catch { /* not JSON */ }
        if (code === 'session_loading') {
          say('status', pickRefusalNotice({ code }))
          return
        }
      }
      // 404 means the backend no longer holds a future for this id — the turn
      // was stopped, timed out, or the process was replaced. The card is an
      // orphan: leaving it up makes every button look broken, so clear it and
      // say why instead of only logging to the console.
      if (isNotFoundError(err)) {
        settle('stale')
        setApprovalEnd('over')
        // Say WHOSE request timed out when it was unattended: those sources
        // deny-fast on a short window, so by the time a human reads the card
        // the job has usually been denied and moved on. Otherwise the sentence
        // every approval surface uses for a refused press: the request may have
        // expired, been decided elsewhere or been replaced, and a 404 does not
        // say which.
        say('status',
          approvalIsUnattended
            ? i18nT('components.chatInput.that_request_already_timed_out_and_was_denied', { source: approvalSource })
            : i18nT('components.approvalCard.approval_no_longer_pending')
        )
        return
      }
      // eslint-disable-next-line no-console -- surface real approval-resolution failures to the dev console
      console.error('Approval failed:', err)
      say('error', i18nT('components.chatInput.could_not_submit_that_decision_see_the_console_f'))
    }
    // A card that names no request has nothing live behind it.
    if (!approvalTarget) {
      fail(noPendingApprovalError())
      return
    }
    // A sub-agent's override card is a coordinator request: its decide route
    // takes the override, from the owner alone, bound to the record's instance.
    if (isDenyOverride && approvalTarget.origin === 'coordinator') {
      if (decision === 'deny_override_once') api.decideApproval(approvalTarget, 'deny_override_once', responseId).then(finish).catch(fail)
      else api.decideApproval(approvalTarget, 'deny_override_session', responseId).then(finish).catch(fail)
      return
    }
    // A chat's own override is slot-scoped and owner-only on the server, bound
    // to the card row it was clicked on (`request_mid`): there is no one-shot
    // fallback for it, so with no slot it is not sent.
    if (isDenyOverride && (!activeSlot || approvalTarget.origin !== 'native')) {
      setApprovalSubmitting(false)
      return
    }
    if ((isDenyOverride || TRUST_DECISIONS.includes(decision)) && activeSlot) {
      // Defence in depth: the Trust controls are not rendered for unattended
      // sources or coordinator requests, but never let a trust grant be applied
      // on their behalf. The grant would land on THIS slot (api.approveChatSlot
      // is slot-scoped), widening its auto-approval surface for work that is not
      // this session. Downgrade to a one-shot allow instead of over-granting.
      if (approvalTarget.origin !== 'native' || (!isDenyOverride && approvalIsUnattended)) {
        effective = 'approved'
        api.decideApproval(approvalTarget, 'approve', responseId).then(finish).catch(fail)
        return
      }
      // Bound to the row this card showed, like every other decide: a stale
      // card's grant must not land on a same-id request that replaced it.
      const extra: Record<string, string | number> = { request_id: approvalTarget.id, origin: 'native', request_mid: approvalTarget.mid, response_id: responseId }
      if (pattern) extra.pattern = pattern
      if (ttlSeconds !== undefined) extra.ttl_seconds = ttlSeconds
      api.approveChatSlot(activeSlot, decision, extra).then(() => {
        if (decision === 'always_allow_tool') void qc.invalidateQueries({ queryKey: ['mcp-tool-grants'] })
        finish()
      }).catch(fail)
    } else if (reason && decision !== 'approved' && activeSlot && approvalTarget.origin === 'native' && !approvalIsUnattended) {
      // A rejection's reason travels only on the slot route, the one the server
      // takes it on, bound to the row this card showed like every other decide.
      const extra: Record<string, string> = {
        request_id: approvalTarget.id, response_id: responseId, origin: 'native', request_mid: approvalTarget.mid, reason,
      }
      const slot = activeSlot
      const lessonKey = lessonSessionKey
      // The lesson goes only after the rejection landed, through the one route
      // that writes lessons, as this chat's session (its store, its memory mode)
      // and as whoever clicked. `saveRejectionLesson` never rejects, so a refused
      // lesson never reaches `fail` and the rejection stands.
      api.approveChatSlot(slot, decision, extra)
        .then(async () => {
          if (lesson) lessonOutcome = await saveRejectionLesson(lesson, lessonKey)
          finish()
        })
        .catch(fail)
    } else {
      // `toApiDecision` fails closed: anything but an allow or a reject-once
      // (a trust verb with no slot to hold it) goes out as a reject, so the
      // receipt names a reject.
      if (decision !== 'approved' && decision !== 'rejected_once') effective = 'rejected'
      // A saved Always allow approves this one call: what the owner saved is the rest.
      const target = withReceipt ? asNamed(approvalTarget, approvalSessionAllow) : approvalTarget
      api.decideApproval(target, toApiDecision(decision), responseId).then(finish).catch(fail)
    }
  }, [approvalId, approvalKey, approvalTarget, approvalMeta, pendingApproval, pendingApprovalIndex, activeSlot, lessonSessionKey, approvalIsUnattended, approvalSource, approvalMode, approvalFullCommand, approvalBaseCommand, approvalBrowserTrustClass, approvalSessionAllow, dispatch, teamAttribution, viewerIds, markSettled, qc, paneOnline, tell])

  // The reject-approval chord reaches this pane's bar as an event on its action
  // row (`rejectPendingApproval`). State, not a ref: the row mounts with the
  // approval. A layout effect, so no press reaches a replaced approval's handler.
  const [approvalActionsRow, approvalActionsRef] = useState<HTMLDivElement | null>(null)
  useLayoutEffect(() => {
    if (!approvalActionsRow) return
    const rejectOnce = () => handleApprovalAction('rejected_once')
    approvalActionsRow.addEventListener(REJECT_APPROVAL_EVENT, rejectOnce)
    return () => approvalActionsRow.removeEventListener(REJECT_APPROVAL_EVENT, rejectOnce)
  }, [approvalActionsRow, handleApprovalAction])

  useLayoutEffect(() => {
    if (!ghostWanted || keepsComposer) return
    const scroller = paneTranscript(approvalActionsRow)
    if (scroller && foldMovesRows(scroller)) setGhostHeld(true)
  }, [ghostWanted, keepsComposer, approvalActionsRow])
  // Declared after the hold, so a new approval's commit clears it last.
  useLayoutEffect(() => {
    setGhostHeld(false)
  }, [approvalToolCallId])

  // The held ghost goes when the reader scrolls this pane's transcript: a wheel,
  // a finger, a scrolling key or a grab on its scrollbar. Input anywhere else
  // (the card's own command box, another pane, a plain press) moves nothing
  // here, and neither does a downward input at the bottom, so those keep it:
  // each release there would fold and unfold the composer once more.
  useEffect(() => {
    if (!ghostHeld) return
    const scroller = paneTranscript(approvalActionsRow)
    if (!scroller) return
    return attachUserScrollIntent(scroller, (dir) => {
      if (!dir) return
      if (dir === 'down' && scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop <= 1) return
      setGhostHeld(false)
    })
  }, [ghostHeld, approvalActionsRow])

  return {
    pendingApproval, safetyReasonInChat, hasApproval, approvalId, approvalSubmitting, approvalEnd, approvalPickerSignal, setApprovalPickerSignal,
    approvalModeAdjusted, approvalNudgeActive, dismissApprovalNudge, hideApprovalNudge,
    approvalNotice, setApprovalNotice, approvalNoticeKind, approvalReceiptKey, approvalReceiptSlot, showApprovalError, showApprovalStatus,
    approvalToolInput, approvalIsReadOnly, approvalFullCommand, approvalBaseCommand, approvalIsShell, approvalTakesReason, approvalMid, approvalKey,
    approvalTrustCommandGrantable, approvalTrustBaseGrantable, approvalTrustAllGrantable, approvalIsUnattended, approvalTrustGrantable,
    approvalBrowserTrustClass, approvalAlwaysAllowRef, approvalAlwaysAllowRefusal,
    approvalDenyRule, approvalDenyDetail, approvalDenyFamily, approvalDenyCommand, approvalDenyIrreversible, approvalDenyOnly, approvalDenySession, approvalSessionAllow,
    approvalSoftConfirm, approvalSoftConfirmWhy, approvalSoftConfirmAlways, approvalSoftConfirmExact, approvalSoftConfirmRoot, approvalSoftConfirmRule,
    approvalLabelRaw, approvalToolCallId, approvalPurpose, approvalTs, approvalStep, approvalLabel, approvalTitle, approvalPurposeLine, approvalMcpServer, approvalToolName, approvalRaisedBy, approvalSubagentTask, approvalAskedBySubagent, showGhost, canShowInChat, showInChat, handleApprovalAction,
    approvalActionsRef, approvalSpawnReason, approvalModeSetAside, openApprovalCount,
  }
}

export function useSpawnApprovals({ slotId, slotApprovalChrome, dispatch, showApprovalError, showApprovalStatus }: {
  slotId: string | null
  slotApprovalChrome: boolean
  dispatch: AppDispatch
  showApprovalError: (message: string) => void
  showApprovalStatus: (message: string) => void
}) {
  const paneOnline = usePaneOnline()
  // Pending sub-agent SPAWN approvals for this slot (blocked on user approval).
  // Surfaced as a top-level banner with inline Approve/Reject so the user can
  // resolve pending spawns without leaving the composer. A single pending spawn
  // gets a compact one-line row; with several, the header carries Approve all /
  // Reject all and each sub-agent gets its own row with per-agent Approve/Reject
  // (so one can be run and another rejected). "Review in panel" opens the
  // Subagents tab for the fuller per-agent view (task + streaming output).
  // Resolution goes through the same api.decideApproval + markSubagentApproving
  // path the panel uses, so the two surfaces stay consistent for a given id.
  const pendingSpawnApprovalsRaw = useAppSelector(s => selectSlotPendingSpawnApprovals(s, slotId), shallowEqual)
  const pendingSpawnApprovals = slotApprovalChrome ? pendingSpawnApprovalsRaw : EMPTY_SPAWN_APPROVALS
  const reviewSpawnApprovals = useCallback(() => { dispatch(openActivityToTab('subagents')) }, [dispatch])
  // True once every pending spawn is mid-resolution — swaps the header buttons
  // for a "Resolving…" note. Cards stay in the pending list (status is still
  // 'pending') until the backend confirms, so the banner remains mounted.
  const spawnApprovalsResolving = pendingSpawnApprovals.length > 0 && pendingSpawnApprovals.every(a => a.approving)
  // The card whose liveness read, sent from here after a gone refusal, failed.
  // A notice of its own, not the shared approval notice: the refusal and the
  // failed read are two facts, and the read fails a microtask after the
  // refusal is shown, so one slot would wipe the only report of the refusal.
  // The activity card keeps the same two apart (actionError / livenessError).
  // Shown only while that card is still gone and unresolved: any reader that
  // settles it (the chip's poll, a spawn frame) makes the notice false. Same
  // bounded lifetime as the approval notice; the chip's poll keeps retrying
  // and reports its own failed read.
  const [livenessFailedFor, setLivenessFailedFor] = useState<string | null>(null)
  useEffect(() => {
    if (!livenessFailedFor) return
    const t = setTimeout(() => setLivenessFailedFor(null), 8000)
    return () => clearTimeout(t)
  }, [livenessFailedFor])
  const livenessStillOpen = useAppSelector(s => {
    if (!livenessFailedFor) return false
    const card = selectSlotSubagents(s, slotId)[livenessFailedFor]
    return !!card && isSpawnApprovalGone(card)
  })
  const spawnLivenessError = slotApprovalChrome && livenessStillOpen
    ? i18nT('pages.chat.subagentProgressBar.liveness_check_failed')
    : null
  const dismissSpawnLivenessError = useCallback(() => setLivenessFailedFor(null), [])
  // A refusal that proves the approval gone, or a card that names no request
  // (nothing live to decide, so nothing is sent), is withdrawn through the one
  // owner both surfaces read (#11180), instead of leaving buttons that can only
  // re-send it. The refusal names the request the card was raised for, so a
  // newer request that took over the id keeps its card live.
  const withdrawGoneSpawn = useCallback((a: SubagentActivity, target: CoordinatorApprovalTarget | null) => {
    const approvalId = a.approval_id
    if (!approvalId) return
    dispatch(markSubagentApprovalGone({ id: a.id, approval_id: approvalId, target }))
    // Status, not an error (nothing the user did failed), reported once,
    // by the surface that sent it. The chip and the activity card show
    // this id's liveness as neutral status too.
    showApprovalStatus(i18nT('components.approvalCard.approval_no_longer_pending'))
    // The liveness read that settles the card. A refusal leaves it
    // unresolved (the chip's poll retries) and is reported, not swallowed,
    // on its own notice so the refusal above stays on screen: until the
    // read answers, the composer stays blocked on this card.
    if (slotId) {
      dispatch(reconcileGoneSubagent({ slot: slotId, id: a.id, approval_id: approvalId })).unwrap()
        .then(() => setLivenessFailedFor(prev => (prev === a.id ? null : prev)))
        .catch(() => setLivenessFailedFor(a.id))
    }
  }, [dispatch, slotId, showApprovalStatus])
  const resolveOneSpawn = useCallback((a: SubagentActivity, action: 'approve' | 'reject') => {
    if (!a.approval_id || a.approving || !paneOnline) return
    // Bound to the request the spawn card was raised for; one that names none
    // has nothing live to decide.
    const target = a.approval_target
    if (!target) {
      withdrawGoneSpawn(a, null)
      return
    }
    dispatch(markSubagentApproving({ id: a.id, approving: true }))
    api.decideApproval(target, action).then(() => {
      // Terminate a rejected card optimistically so the banner does not depend
      // on a WebSocket round trip. The slot-scoped `approval_resolved` frame
      // converges this state idempotently when it arrives. An approved spawn
      // also converges through its spawn/chunk/done stream, while a rejected
      // spawn emits no lifecycle events beyond the resolution frame. A person's
      // no is a stop, not a failure, as the WS retire path records it.
      if (action === 'reject' && slotId) {
        dispatch(sseSubagentDone({ slot: slotId, id: a.id, elapsed: 0, outcome: 'stopped', start_rejected: true }))
      }
    }).catch((err: unknown) => {
      if (isTerminalApprovalRefusal(err)) {
        withdrawGoneSpawn(a, target)
        return
      }
      // Any other failure left the decision unrecorded: the buttons come back
      // for a retry, and the notice says so through the same error surface and
      // sentence the panel uses for this id.
      dispatch(markSubagentApproving({ id: a.id, approving: false }))
      const reason = err instanceof Error ? err.message : ''
      showApprovalError(reason
        ? i18nT('components.approvalCard.decision_not_recorded_error', { error: reason })
        : i18nT('components.approvalCard.decision_failed'))
    })
  }, [dispatch, slotId, showApprovalError, withdrawGoneSpawn, paneOnline])
  // A prompt that carries a reason (``approvalReason``) is approved on its own row
  // or card, where its sentence is shown; a bulk reject still covers it.
  const resolveSpawnApprovals = useCallback((action: 'approve' | 'reject') => {
    for (const a of pendingSpawnApprovals) {
      if (action === 'approve' && a.approvalReason) continue
      resolveOneSpawn(a, action)
    }
  }, [pendingSpawnApprovals, resolveOneSpawn])

  return {
    pendingSpawnApprovals, reviewSpawnApprovals, spawnApprovalsResolving, resolveOneSpawn, resolveSpawnApprovals,
    spawnLivenessError, dismissSpawnLivenessError,
  }
}
