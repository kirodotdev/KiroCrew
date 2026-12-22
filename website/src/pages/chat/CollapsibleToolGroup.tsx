import { useState, useEffect, useRef, memo, type ReactNode } from 'react'
import { CheckCircle, ChevronRight, Handshake, Ban, Wrench, AlertTriangle } from 'lucide-react'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { purposeFromToolArgs } from '../../utils/toolPurpose'
import { deriveToolCallTitle } from '../../utils/toolCallTitle'
import { showInvisible } from '../../utils/invisibleText'
import { ToolInputText } from '../../components/ToolInputText'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { ApiError } from '../../api/client'
import { isTerminalApprovalRefusal } from '../../api/apiError'
import { useRowDisclosure } from './rowDisclosure'
import { useReasoningStartsExpanded, useToolCallsStartExpanded } from '../../hooks/useToolCallsStartExpanded'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { sessionAllowLabel } from '../../components/chat-input/sessionAllow'
import { SessionRiskLine } from '../../components/HighRiskLine'
interface CollapsibleToolGroupProps {
  count: number
  /** Every counted row is a reasoning step rather than a tool call. The resting
   *  pill then reads "Worked through N steps" with no wrench, the words TurnBlock
   *  uses for a reasoning fold, instead of "N tool calls". Approval, running and
   *  resolved states are unchanged. */
  reasoningOnly?: boolean
  autoExpand?: boolean
  disclosureKey?: string
  hasPermission?: boolean
  isRunning?: boolean
  children: ReactNode
  /** Permission message meta — used to extract command preview when approval pending. */
  permissionMeta?: Record<string, unknown>
  /**
   * Meta for EVERY pending permission in this group. When batching (>1 pending
   * + a batch handler), the row previews all N commands one `<pre>` each so the
   * human sees every call "Approve all N" will resolve — closing the
   * approve-unseen gap where only `permissionMeta` (the newest) was shown. For
   * a single pending approval this is unused; the row previews `permissionMeta`.
   */
  permissionMetas?: Record<string, unknown>[]
  /** Number of pending permission messages in this group (shown as indicator when > 1). */
  pendingPermCount?: number
  /** Callback for approve/reject (and trust, only when `canTrust`) — same as PermissionMessage.onApprove.
   *  MUST return the request's promise: it feeds `submitDecision`'s rollback
   *  (rejection restores the buttons). No `void` arm, so a fire-and-forget
   *  handler — the shape behind #5524 — cannot compile here. */
  onApprove?: (decision: string) => Promise<unknown>
  /**
   * Batch resolver: apply one decision to EVERY unresolved permission in this
   * group in a single click (Req 4.1-4.4). Wired only by hosts that can resolve
   * each pending approval id (ChatEmbed, via ChatMessageList). Used in place of `onApprove` when
   * `pendingPermCount > 1`; when there is a single pending approval the row
   * keeps the id-scoped `onApprove` path unchanged. Like `onApprove`, MUST
   * return the settle promise so `submitDecision`'s rollback restores the
   * buttons if any resolve fails. Gate-denied (TOOL_DENY) calls never surface
   * as pending permissions (backend gate; locked by the T5-guard test), so no
   * client-side exclusion is needed here.
   */
  onApproveBatch?: (decision: string) => Promise<unknown>
  /**
   * Offer the standing-trust tier. FAIL-CLOSED: leave unset unless this mount's
   * `onApprove` routes to an endpoint that actually RECORDS standing trust
   * (POST /api/chat/slots/{slot}/approve carries the decision verbatim).
   * The common resolve path — ChatPage's `toApiDecision` into a one-shot
   * `api.decideApproval` — has no trust verb, so offering Trust there (or
   * labelling a decision "Trusted") overstates the grant: the next identical
   * call prompts again (#5400 on the spawn card, #5434 on this row).
   */
  canTrust?: boolean
  /**
   * Offer the "Ask the agent" hand-off on the failed-decision notice. Default
   * `true`. A host holding unsaved local state the hand-off's navigation would
   * drop (ChatEmbed's composer draft) passes `false`.
   */
  askAgent?: boolean
  /** Callback to open the Activity Viewer. */
  onViewActivity?: () => void
  /** Whether the Activity Viewer is currently open. */
  activityOpen?: boolean
}

/** Extract a human-readable command preview from permission meta. */
function extractPreview(meta?: Record<string, unknown>): string {
  if (!meta) return ''
  const ti = meta.tool_input
  if (typeof ti === 'string') return ti
  if (ti && typeof ti === 'object') {
    const obj = ti as Record<string, unknown>
    if (typeof obj.command === 'string') return obj.command
    // Pretty-print (2-space indent) so nested structure renders as real line
    // breaks in the <pre whitespace-pre-wrap> card, instead of a single
    // unreadable line with escaped \n / \t sequences.
    return JSON.stringify(ti, null, 2)
  }
  // Last resort: the agent-authored purpose line, read by shape so a
  // paraphrased key spelling still previews (see utils/toolPurpose).
  return purposeFromToolArgs(meta)
}

/**
 * The argument-derived title for the call being approved (`List files in src`,
 * `Session send: <target>`), or '' when no template applied. Shown as a heading
 * ABOVE the verbatim command, never instead of it: the human vets the bytes
 * that will run, and a prose title on its own is exactly the shape users
 * rejected in claude-agent-acp#1068. Reads the optional `tool_kind` /
 * `tool_name` / `mcp_server` the backend stamps on the permission meta and
 * falls back to the title alone when a card predates them.
 */
function derivedHeading(meta?: Record<string, unknown>): string {
  if (!meta) return ''
  const str = (v: unknown) => (typeof v === 'string' ? v : '')
  const d = deriveToolCallTitle({
    title: str(meta.tool_title),
    kind: str(meta.tool_kind),
    rawInput: meta.tool_input,
    isShell: meta.is_shell === '1' || meta.is_shell === true,
    toolName: str(meta.tool_name),
    mcpServer: str(meta.mcp_server),
  })
  return d.derived ? d.title : ''
}

/** Collapsible row that wraps tool/thinking/permission messages — collapsed unless autoExpand or the
 *  "Tool calls start expanded" chat setting is on (for a reasoning-only group, or "Reasoning starts
 *  expanded"). */
const CollapsibleToolGroup = memo(function CollapsibleToolGroup({ count, reasoningOnly = false, autoExpand, disclosureKey, hasPermission, isRunning, children, permissionMeta, permissionMetas, pendingPermCount, onApprove, onApproveBatch, canTrust, askAgent = true, onViewActivity, activityOpen }: CollapsibleToolGroupProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // The chat setting (#18254) raises the resting state from collapsed to
  // expanded; liveness (autoExpand) can still open a row on top of it.
  const reasoningStartsExpanded = useReasoningStartsExpanded()
  const startExpanded = useToolCallsStartExpanded() || (reasoningOnly && reasoningStartsExpanded)
  const restingExpanded = !!autoExpand || startExpanded
  const [expanded, setExpanded] = useRowDisclosure(disclosureKey, restingExpanded)
  const userToggled = useRef(false)
  const buttonsRef = useRef<HTMLDivElement | null>(null)
  // The approval on screen now; a press that settles for another one is stale.
  const shownApprovalId = useRef(permissionMeta?.approval_id)
  const [submitting, setSubmitting] = useState(false)
  const [localResolved, setLocalResolved] = useState<string | null>(null)
  const [failure, setFailure] = useState<{ terminal: boolean; message: string; attempted: string } | null>(null)
  const needsAttention = !!hasPermission && !localResolved
  // A press the server refused as gone leaves nothing to decide: the header
  // drops its pending dot and "Approval needed" and reads as a plain tool
  // group, while the notice below says what became of the request.
  const headerPending = needsAttention && !failure?.terminal

  // Skip the first run: on mount the disclosure already starts from
  // `restingExpanded` (the fallback above), and writing it here would overwrite
  // a choice the store kept for this row while it was virtualised out.
  const restingMounted = useRef(false)
  useEffect(() => {
    if (!restingMounted.current) { restingMounted.current = true; return }
    if (!userToggled.current) setExpanded(restingExpanded)
  }, [restingExpanded, setExpanded])

  // Reset approval state when permission props change (new approval arrives),
  // including a new approval at the same count: a gone one must not hide it.
  useEffect(() => {
    shownApprovalId.current = permissionMeta?.approval_id
    setLocalResolved(null)
    setSubmitting(false)
    setFailure(null)
  }, [hasPermission, pendingPermCount, permissionMeta?.approval_id])

  // Return to the resting state when tools finish running (unless user manually
  // toggled): collapsed by default, still open when the chat setting is on.
  const wasRunning = useRef(false)
  useEffect(() => {
    if (wasRunning.current && !isRunning && !userToggled.current) setExpanded(startExpanded)
    wasRunning.current = !!isRunning
  }, [isRunning, setExpanded, startExpanded])

  // The 'trust' entries are reachable only from a `canTrust` mount (see the
  // prop's contract above): a mount resolving through a one-shot
  // `api.decideApproval` never offers the Trust button, so it can
  // never wear a "Trusted" label it did not earn (#5400, #5434).
  const decisionLabel: Record<string, ReactNode> = { approved: <><CheckCircle className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.approved')}</>, trust: <><Handshake className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.trusted')}</>, rejected: <><Ban className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.rejected')}</> }
  const labelNode = localResolved
    ? (decisionLabel[localResolved] || <><CheckCircle className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.resolved')}</>)
    : headerPending
      ? (pendingPermCount && pendingPermCount > 1 ? <><AlertTriangle className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.approvals_pending_count', { count: pendingPermCount })}</> : <><AlertTriangle className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.approval_needed')}</>)
      : isRunning
        ? <><Wrench className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.running_tools')}</>
        : reasoningOnly
          ? <>{i18nT('pages.chat.turnBlock.worked_through_step', { count })}</>
          : <><Wrench className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.tool_call', { count: count })}</>
  const labelText = localResolved
    ? (localResolved === 'approved' ? i18nT('pages.chat.collapsibleToolGroup.approved') : localResolved === 'trust' ? i18nT('pages.chat.collapsibleToolGroup.trusted') : i18nT('pages.chat.collapsibleToolGroup.rejected'))
    : headerPending ? i18nT('pages.chat.collapsibleToolGroup.approval_needed') : isRunning ? i18nT('pages.chat.collapsibleToolGroup.running_tools') : reasoningOnly ? i18nT('pages.chat.turnBlock.worked_through_step', { count }) : i18nT('pages.chat.collapsibleToolGroup.tool_call', { count: count })

  const preview = needsAttention ? sanitizeLlmOutput(extractPreview(permissionMeta)) : ''
  // Heading over the single-call preview; '' when the command is already the
  // clearest statement of the call (nothing to add above the <pre>).
  const heading = needsAttention ? sanitizeLlmOutput(derivedHeading(permissionMeta)) : ''

  // Per-call previews for batch mode: one row per pending call, so the row shows
  // EVERY command "Approve all N" will resolve — in FULL, not truncated (a
  // truncated preview could hide a destructive suffix on a command with a benign
  // prefix at the human-vetting boundary). Each <pre> is height-bounded +
  // scrollable (below), so the full text never breaks layout. A meta with no
  // derivable command is NOT dropped — it renders a placeholder row (text: '')
  // so the rendered row count always equals pendingPermCount; dropping it would
  // let "Review all N" promise more rows than it shows and let a preview-less
  // call be approved sight-unseen (the exact gap this fix closes).
  const batchPreviews: string[] = needsAttention && permissionMetas && permissionMetas.length > 1
    ? permissionMetas.map(m => sanitizeLlmOutput(extractPreview(m)))
    : []
  // The full list is rendered inside a bounded, scrollable container (below), so
  // EVERY pending command stays reachable — no call is hidden from "Approve all
  // N" — while the Approve/Reject row stays above the fold on a large fan-out.

  // Dispatch an approval decision, optimistically reflecting it locally and rolling
  // back on failure. Logs failures for diagnostics via the error console.
  // When more than one approval is pending in this group AND the host supplied a
  // batch resolver, one click applies the decision to every pending call (Req 4.1-4.4);
  // otherwise the id-scoped single-approval path is used unchanged.
  // A first-use AWS card is never approved in a batch, whose rows show two lines of each
  // input; nor is a card whose yes covers the rest of the session, which this row must name.
  const isBatch = !!onApproveBatch && !!pendingPermCount && pendingPermCount > 1
    && !permissionMetas?.some(m => m.aws_first_use === '1' || !!m.session_allow)
  // A security-rule override card takes only its own allow choices or a
  // rejection, and this row offers no allow choice: it keeps Reject alone.
  const overrideCard = !isBatch && !!permissionMeta?.deny_override_rule
  const submitDecision = (decision: string) => {
    const askedFor = permissionMeta?.approval_id
    setFailure(null)
    setSubmitting(true)
    setLocalResolved(decision)
    // Batch only approve/reject. 'trust' records a STANDING grant and is never
    // batched: the trust tier is fail-closed (#5400/#5434) and must stay
    // id-scoped to the single owned id, so it always routes through onApprove.
    const batchThis = isBatch && decision !== 'trust'
    void Promise.resolve()
      .then(() => (batchThis ? onApproveBatch!(decision) : onApprove?.(decision)))
      .catch((err) => {
        // Intentional error diagnostic: surfaces a failed approval round-trip.
        // eslint-disable-next-line no-console
        console.error('Approval failed:', err)
        // Another approval has taken this one's place: the refusal is about the
        // first, and the reset above already cleared its press.
        if (shownApprovalId.current !== askedFor) return
        setLocalResolved(null)
        setSubmitting(false)
        const refusal = err instanceof ApiError ? err : null
        setFailure({
          terminal: isTerminalApprovalRefusal(err),
          message: refusal?.message ?? '',
          attempted: decision,
        })
      })
  }

  // Optimistic resolution removes the focused button. On a retryable failure,
  // return focus to the exact attempted decision so a keyboard retry cannot
  // silently choose a different verdict. Terminal refusals have no live action
  // to restore: the approval is already gone.
  useEffect(() => {
    if (!failure || failure.terminal) return
    const buttons = Array.from(buttonsRef.current?.querySelectorAll('button') ?? [])
    if (!buttons.length) return
    const target = failure.attempted === 'approved' ? buttons[0]
      : failure.attempted === 'rejected' ? buttons[buttons.length - 1]
        : buttons.length > 2 ? buttons[1] : buttons[0]
    target.focus()
  }, [failure])

  return (
    <div className="my-1">
      <button
        className={`flex items-center gap-2 px-3 py-2 rounded-md text-[13px] leading-5 font-mono text-muted bg-card ring-1 ring-inset forced-colors:border cursor-pointer transition-all w-full text-left ${headerPending ? 'ring-warn hover:ring-warn/80' : localResolved ? 'ring-ok/60 hover:ring-ok/80' : 'ring-border hover:ring-border-strong'} hover:text-text`}
        onClick={() => { userToggled.current = true; setExpanded(e => !e) }}
        aria-expanded={expanded}
        aria-label={expanded ? i18nT('pages.chat.collapsibleToolGroup.collapse', { name: labelText }) : i18nT('pages.chat.collapsibleToolGroup.expand', { name: labelText })}
      >
        {headerPending ? (
          <span className="relative w-2.5 h-2.5 flex-shrink-0" aria-label={i18nT('pages.chat.collapsibleToolGroup.approval_needed')}>
            <span className="absolute inset-0 rounded-full bg-warn animate-ping opacity-60" />
            <span className="relative block w-2.5 h-2.5 rounded-full bg-warn" />
          </span>
        ) : localResolved ? (
          <span className="w-2.5 h-2.5 rounded-full bg-ok flex-shrink-0" aria-label={i18nT('pages.chat.collapsibleToolGroup.resolved')} />
        ) : isRunning ? (
          <span className="w-2.5 h-2.5 rounded-full bg-ok animate-pulse flex-shrink-0" aria-label={i18nT('pages.chat.collapsibleToolGroup.running')} />
        ) : (
          // Lucide, never a text glyph: AUTOSDE use-lucide-icons / no-emoji-as-icons
          // are blocking on src/**/*.tsx, and the label carries the name, so the
          // indicator is decorative. 13px and px-3 match RecoveryCard and
          // CompactionCard, so stacked disclosure rows share one chevron column.
          <ChevronRight size={13} aria-hidden="true" className={`flex-shrink-0 transition-transform duration-150 ${expanded ? 'rotate-90' : ''}`} />
        )}
        <span>{labelNode}</span>
      </button>

      {/* Inline approval: command preview + action buttons. Rendered in BOTH
          disclosure states: a pending group auto-expands while the agent is
          running (ChatMessageList sets autoExpand on recent running groups),
          and grouped permission messages render null inside the children, so
          gating this row on !expanded left the expanded pending group with no
          actionable buttons — a dead end exactly while the agent is parked
          waiting on the user (#5487). */}
      {needsAttention && (onApprove || onApproveBatch) && (isBatch ? batchPreviews.length > 0 : !!preview) && (
        // The amber bar marks a request still waiting; after a refusal for one
        // that is gone it takes the group's own neutral bar.
        <div data-testid="tool-group-approval-preview" className={`mt-1 ml-4 pl-3 ${failure?.terminal ? 'shadow-[inset_2px_0_0_0_var(--border)]' : 'shadow-[inset_2px_0_0_0_var(--color-amber-400)]'} forced-colors:border-l-2`}>
          {isBatch ? (
            <>
              {/* Batch: preview EVERY pending call so "Approve all N" is not a
                  blind approval — the human sees each command being resolved. */}
              <div className="text-[12px] leading-5 text-muted mb-1">{i18nT('pages.chat.collapsibleToolGroup.batch_preview_all', { count: pendingPermCount })}</div>
              {/* Every pending command renders; the container is height-bounded and
                  scrolls, so nothing is hidden AND the buttons stay above the fold
                  even on a large fan-out. */}
              <div className="max-h-[15em] overflow-y-auto mb-2">
                {batchPreviews.map((p, i) => (
                  p
                    ? <pre key={i} className="bg-bg-hover rounded-md px-3 py-2 text-[13px] leading-5 font-mono overflow-x-auto whitespace-pre-wrap break-all max-h-[4.5em] overflow-y-auto mb-2 last:mb-0"><ToolInputText text={p} escapeHidden /></pre>
                    : <div key={i} className="bg-bg-hover rounded-md px-3 py-2 text-[13px] leading-5 italic text-muted mb-2 last:mb-0">{i18nT('pages.chat.collapsibleToolGroup.batch_preview_none')}</div>
                ))}
              </div>
            </>
          ) : (
            <>
              {heading && <div className="text-[12px] leading-5 text-muted mb-1" data-testid="approval-derived-title">{showInvisible(heading)}</div>}
              {/* The FULL command, for the same reason the batch rows are full: a
                  cut preview can hide a destructive suffix behind a benign prefix
                  at the one point the human vets what will run. The box is
                  height-bounded and scrolls, so a long call cannot push the
                  buttons below the fold. */}
              <pre className="bg-bg-hover rounded-md px-3 py-2 text-[13px] leading-5 font-mono overflow-x-auto whitespace-pre-wrap break-all max-h-[15em] overflow-y-auto mb-2"><ToolInputText text={preview} escapeHidden /></pre>
            </>
          )}
        </div>
      )}
      {needsAttention && onApprove && !overrideCard && !failure?.terminal && <SessionRiskLine sessionAllow={permissionMeta?.session_allow} className="mt-1 ml-4 pl-3 text-[12px]" />}
      {needsAttention && (onApprove || onApproveBatch) && !failure?.terminal && (
        <div ref={buttonsRef} className="mt-1 ml-4 pl-3 flex gap-2 flex-wrap">
          {!overrideCard && <button disabled={submitting} className="px-3 py-1 rounded-md border border-border bg-transparent text-muted text-[13px] leading-5 cursor-pointer font-body hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all disabled:opacity-50 disabled:cursor-not-allowed" onClick={e => { e.stopPropagation(); submitDecision('approved') }}><CheckCircle className="lucide-inline" /> {isBatch ? i18nT('pages.chat.collapsibleToolGroup.approve_all', { count: pendingPermCount }) : sessionAllowLabel(permissionMeta?.session_allow) || i18nT('pages.chat.collapsibleToolGroup.approve')}</button>}
          {canTrust && !isBatch && !overrideCard && <button disabled={submitting} className="px-3 py-1 rounded-md border border-border bg-transparent text-muted text-[13px] leading-5 cursor-pointer font-body hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all disabled:opacity-50 disabled:cursor-not-allowed" onClick={e => { e.stopPropagation(); submitDecision('trust') }}><Handshake className="lucide-inline" /> {i18nT('pages.chat.collapsibleToolGroup.trust')}</button>}
          <button disabled={submitting} className="px-3 py-1 rounded-md border border-border bg-transparent text-muted text-[13px] leading-5 cursor-pointer font-body hover:text-danger hover:border-danger transition-all disabled:opacity-50 disabled:cursor-not-allowed" onClick={e => { e.stopPropagation(); submitDecision('rejected') }}><Ban className="lucide-inline" /> {isBatch ? i18nT('pages.chat.collapsibleToolGroup.reject_all', { count: pendingPermCount }) : i18nT('pages.chat.collapsibleToolGroup.reject')}</button>
        </div>
      )}

      {/* A gone approval is status: nothing the user did failed. */}
      <StatusNotice tone="info" className="mt-1 ml-4" message={failure?.terminal ? i18nT('components.approvalCard.approval_no_longer_pending') : null} />
      {failure !== null && !failure.terminal && (
        // Hand-off on by default. The approval buttons hold no draft of their
        // own, and the main chat's composer draft is persisted per slot (ChatPage
        // saves it on slot switch) while the hand-off opens a FRESH slot.
        // No hand-off when the host passes `askAgent={false}`: ChatEmbed's
        // composer draft is unsaved local state the navigation would drop.
        <ErrorNotice variant="inline" className="mt-1 ml-4 pl-3" askAgent={askAgent} message={failure.message
          ? i18nT('components.approvalCard.decision_not_recorded_error', { error: failure.message })
          : i18nT('components.approvalCard.decision_failed')} />
      )}

      {expanded && <div className="mt-1 ml-4 pl-3 shadow-[inset_2px_0_0_0_var(--border)] forced-colors:border-l-2 flex flex-col gap-1">
        {children}
        {onViewActivity && !activityOpen && <button className="text-[12px] leading-5 text-accent hover:underline cursor-pointer font-body self-start mt-1" onClick={onViewActivity}>{i18nT('pages.chat.collapsibleToolGroup.view_full_activity')}</button>}
      </div>}
    </div>
  )
})

export default CollapsibleToolGroup
