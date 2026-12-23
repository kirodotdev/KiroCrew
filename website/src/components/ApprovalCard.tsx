import { useEffect, useRef, useState } from 'react'
import { CheckCircle, Handshake, Ban, Package, Wrench } from 'lucide-react'
import ToolInputPreview from './ToolInputPreview'
import { showInvisible } from '../utils/invisibleText'
import TrustDropdown from './TrustDropdown'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { ApiError } from '../api/client'
import { isTerminalApprovalRefusal } from '../api/apiError'
import { baseCommandLabel } from '../utils/trustPatterns'
import { haptic } from '../lib/haptic'

import { Trans } from 'react-i18next'
import { i18nT } from '../i18n/t'
import { guideTrustRoot, GuideTrustRootProvider } from '../guide/trustRoot'
import RejectDropdown, { type RejectDraft } from './RejectDropdown'
import { saveRejectionLesson, type LessonOutcome } from '../utils/rejectionLesson'
type ApprovalCardProps = {
  title: string; toolInput: string; showButtons: boolean; showTrust?: boolean
  /** False when the approval has no tool command behind it (for example, an
      agent-role channel approval): forwarded to TrustDropdown so command-
      scoped tiers are not offered for that card. */
  hasCommand?: boolean
  /** The base the SERVER would grant for the base tier, when the surface
      knows it (a channel approval's `meta.base_command`). Overrides the
      first-token derivation below, which can only guess: for a compound
      command it names one segment of a grant the server refuses. */
  baseCommand?: string
  /** The server's verdict on whether the base tier can be recorded for this
      approval. `false` withholds the tier; `undefined` (a surface without the
      fact, or a legacy message) keeps the shell-title derivation. */
  baseDerivable?: boolean
  // Passed through to TrustDropdown: a surface whose `trust` decision grants
  // more than the session (e.g. channel-wide, persisted) labels the real grant.
  trustAllLabelKey?: string
  /** Same, for the per-command tiers: a surface whose grants are scoped
      differently from chat's (agent-scoped, until restart) names that scope. */
  trustCommandLabelKey?: string
  trustBaseLabelKey?: string
  /** Post-decision confirmation per trust tier, so the card restates the
      scope the reader just granted instead of one sentence for all three.
      A tier without a key keeps the generic confirmation. A `trust_command`
      key shows the command through a `<mono/>` slot, never `{{cmd}}`. */
  trustedLabelKeys?: Partial<Record<'trust' | 'trust_command' | 'trust_base', string>>
  /** Extra interpolation values for the keys above (e.g. the agent role),
      beside the `cmd` / `base` the card supplies itself. */
  labelValues?: Record<string, string>
  /** Set when the server hands a rejection's reason to the model for this
   *  request (a channel approval's `meta.rejection_reason_accepted`): Reject then
   *  opens the reject menu with a box for one, and Remember this. */
  takesReason?: boolean
  /** MUST return the request's promise: it feeds the optimistic-state rollback
   *  below (rejection restores the buttons). No `void` arm, so a fire-and-forget
   *  handler — the shape behind #5524 — cannot compile here. `reason` is passed
   *  only with a rejection that carries one. */
  onApprove: (decision: string, pattern?: string, reason?: string) => Promise<unknown>
}

/** An approval prompt is the agent's own ceiling: the card and what it portals (its trust menu) are a trust-root region. */
export default function ApprovalCard(props: ApprovalCardProps) {
  return <GuideTrustRootProvider><ApprovalCardBody {...props} /></GuideTrustRootProvider>
}

function ApprovalCardBody({ title, toolInput, showButtons, showTrust = true, hasCommand = true, baseCommand, baseDerivable, trustAllLabelKey, trustCommandLabelKey, trustBaseLabelKey, trustedLabelKeys, labelValues, takesReason = false, onApprove }: ApprovalCardProps) {
  const [decided, setDecided] = useState<string | null>(null)
  // What became of a Remember this lesson, once the rejection it follows landed.
  const [lessonOutcome, setLessonOutcome] = useState<LessonOutcome | null>(null)
  // null = no failure. `terminal` marks a refusal that retrying can never
  // clear; `message` is the server's own refusal text ('' = a response-less
  // transport failure, which renders the generic hedged copy — raw fetch
  // internals like "Failed to fetch" are not user vocabulary).
  const [failure, setFailure] = useState<{ terminal: boolean; message: string; attempted: string; draft?: RejectDraft } | null>(null)
  const buttonsRef = useRef<HTMLDivElement | null>(null)
  // The decided state flips optimistically so the buttons collapse on click,
  // but a rejected decision request rolls it back: a card must never read
  // "Trusted"/"Approved" on a failed POST. An ApiError carries the server's
  // own verdict, so its copy asserts the decision was not recorded; a
  // response-less transport failure proves only that no response arrived, so
  // it hedges with "may not have been recorded". `isTerminalApprovalRefusal`
  // decides which refusals keep their buttons (#11180).
  // `reason` and `lesson` come only from the reject menu: the reason rides the
  // rejection, and the lesson is saved once the rejection has landed.
  const handle = (d: string, pattern?: string, reason?: string, lesson?: string) => {
    setFailure(null)
    setDecided(d)
    // The one tap in the chat that is a consequential decision, felt when the
    // decision has LANDED, not when the button was pressed: an approve the
    // server refuses must never be felt as a success first. A refusal gets the
    // heavier double-buzz so a thumb cannot mistake it for an approval it meant
    // to give. Silent where the device has no engine.
    Promise.resolve(reason ? onApprove(d, pattern, reason) : onApprove(d, pattern)).then(() => {
      haptic(d === 'rejected' ? 'error' : 'success')
      // Sent with no chat key, so the route writes the Crew store: a channel
      // agent is no Bot. A refused lesson leaves the rejection standing, and
      // the decided line below says why.
      if (lesson) void saveRejectionLesson(lesson).then(setLessonOutcome)
    }, (err: unknown) => {
      setDecided(null)
      const refusal = err instanceof ApiError ? err : null
      const terminal = isTerminalApprovalRefusal(err)
      setFailure({
        terminal,
        message: refusal && refusal.message ? refusal.message : '',
        attempted: d,
        draft: !terminal && d === 'rejected' && (reason || lesson) ? { reason: reason ?? '', remember: !!lesson } : undefined,
      })
    })
  }
  // The optimistic unmount dropped keyboard focus to <body>; when the buttons
  // return for a retryable failure, put focus back on the button matching the
  // decision that failed — never a different one, or a keyboard user retrying
  // a failed Reject with Enter would silently APPROVE the command instead.
  // Positional: Approve renders first and Reject last; a trust attempt lands
  // on the dropdown trigger between them.
  useEffect(() => {
    if (!failure || failure.terminal) return
    const buttons = Array.from(buttonsRef.current?.querySelectorAll('button') ?? [])
    if (!buttons.length) return
    const target = failure.attempted === 'approved' ? buttons[0]
      : failure.attempted === 'rejected' ? buttons[buttons.length - 1]
        : buttons.length > 2 ? buttons[1] : buttons[0]
    target.focus()
  }, [failure])
  const borderColor = decided === 'approved' || decided === 'trust' || decided === 'trust_command' || decided === 'trust_base' ? 'border-l-ok' : decided === 'rejected' ? 'border-l-danger' : failure?.terminal ? 'border-l-border' : 'border-l-warn'

  const isShell = title.startsWith('Running: ')
  const normalized = title.replace(/^(Running: |Reading )/, '')
  // Approvals without a command (including agent-role channel approvals) pass
  // `hasCommand=false`; do not derive dead command/base authority from a title.
  // A server-stated base wins over the first-token guess: only the server
  // knows which binary its grant would cover.
  const baseCmd = hasCommand ? (baseCommand || normalized.split(/\s+/)[0] || normalized) : ''
  const trustValues = { cmd: hasCommand ? showInvisible(normalized) : '', base: showInvisible(baseCommandLabel(baseCmd)), ...labelValues }
  // Only the exact-command tier goes through Trans, with the command as the
  // <mono/> chip's child, so it is never parsed as markup. The other tiers stay
  // on i18nT, which shows every value as plain text.
  const trustedLabel = (tier: 'trust' | 'trust_command' | 'trust_base') => tier === 'trust_command'
    ? <Trans i18nKey={trustedLabelKeys?.trust_command ?? 'components.approvalCard.trusted_auto_approving_future_calls'} values={trustValues}
      components={{ mono: <span className="bg-bg-elevated px-1.5 py-0.5 rounded font-mono break-all border border-border">{trustValues.cmd}</span> }} />
    : i18nT(trustedLabelKeys?.[tier] ?? 'components.approvalCard.trusted_auto_approving_future_calls', trustValues)
  // The showButtons branch is a pending request: it reads "<title> wants to
  // run", so a shell title is de-prefixed there -- a "Running:" verb would say
  // the command already runs (#28883). The wrench branch has no sentence, so
  // the raw title keeps its verb ("Running: " / "Reading ") for context.
  const displayTitle = showInvisible(showButtons && isShell ? normalized : title)
  const btnClass = 'px-2.5 py-1 rounded-md border border-border bg-transparent text-muted text-[13px] cursor-pointer font-body hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all'

  return (
    <div className={`bg-card border border-border border-l-[3px] ${borderColor} rounded-md px-3.5 py-2.5 text-sm animate-scale-in`} {...guideTrustRoot}>
      {toolInput
        ? <><strong>{i18nT('components.approvalCard.tool_approval_requested')}</strong></>
        : <>{showButtons ? <><Package className="lucide-inline" /> </> : <><Wrench className="lucide-inline" /> </>}{showButtons
            ? <Trans i18nKey="components.approvalCard.title_wants_to_run" components={{ title: <strong>{displayTitle}</strong> }} />
            : <strong>{displayTitle}</strong>}</>
      }
      {toolInput && <ToolInputPreview toolInput={toolInput} threshold={200} />}
      {showButtons && !decided && !failure?.terminal && (
        // Grouped so a screen reader announces approve / trust / reject as one
        // decision cluster rather than three loose buttons; operators batch-
        // approve, so the controls must read as a set (Req 2.5, WCAG AA). The
        // buttons carry visible text, so their accessible name comes from that
        // text — a redundant aria-label would only override it, so only the
        // otherwise-unnamed group gets an explicit label.
        <div ref={buttonsRef} role="group" aria-label={i18nT('components.approvalCard.actions_group')} className="mt-1.5 flex gap-1.5 flex-wrap">
          <button className={btnClass} onClick={() => handle('approved')}><CheckCircle className="lucide-inline" /> {i18nT('components.approvalCard.approve')}</button>
          {/* Both menus are modal: on touch an outside tap only closes them and never also lands on Approve. */}
          {showTrust && <TrustDropdown modal fullCommand={hasCommand ? normalized : ''} baseCommand={baseCmd} isShell={hasCommand && isShell} hasCommand={hasCommand} showTrustBase={baseDerivable !== false} trustAllLabelKey={trustAllLabelKey} trustCommandLabelKey={trustCommandLabelKey} trustBaseLabelKey={trustBaseLabelKey} labelValues={labelValues} className={btnClass} onAction={(action, pattern) => handle(action, pattern)} />}
          {takesReason
            // The same reject menu as the chat card, with its one choice: this
            // card refuses the one call it shows. Still the last control, so the
            // focus restore below lands on it.
            ? <RejectDropdown modal takesReason batch={false} lessonCall={hasCommand ? normalized : title}
              draft={failure?.draft}
              className={btnClass + ' inline-flex items-center gap-1 hover:!text-danger hover:!border-danger'}
              onAction={(_action, reason, lesson) => handle('rejected', undefined, reason, lesson)} />
            : <button className={btnClass + ' hover:!text-danger hover:!border-danger'} onClick={() => handle('rejected')}><Ban className="lucide-inline" /> {i18nT('components.approvalCard.reject')}</button>}
        </div>
      )}
      {/* A gone approval is status: nothing the user did failed. */}
      <StatusNotice tone="info" className="mt-1.5" testId="approval-card-gone" message={failure?.terminal ? i18nT('components.approvalCard.approval_no_longer_pending') : null} />
      {failure !== null && !failure.terminal && (
        // No hand-off: a failed Reject with a typed reason or Remember this
        // tick keeps that draft in this card's menu for the retry, and opening
        // a chat would discard it. A failed decision with no such draft keeps
        // the hand-off.
        <ErrorNotice variant="inline" className="mt-1.5" askAgent={!failure.draft} testId="approval-card-failure" message={failure.message
          ? i18nT('components.approvalCard.decision_not_recorded_error', { error: failure.message })
          : i18nT('components.approvalCard.decision_failed')} />
      )}
      {decided && (
        <div className="mt-1.5 text-[13px] text-muted">
          {decided === 'approved' && <><CheckCircle className="lucide-inline" /> {i18nT('components.approvalCard.approved')}</>}
          {(decided === 'trust' || decided === 'trust_command' || decided === 'trust_base') && <><Handshake className="lucide-inline" /> {trustedLabel(decided)}</>}
          {decided === 'rejected' && <><Ban className="lucide-inline" /> {lessonOutcome?.saved
            ? i18nT('components.approvalCard.rejected_remembered')
            : i18nT('components.approvalCard.rejected')}</>}
        </div>
      )}
      {decided === 'rejected' && lessonOutcome && !lessonOutcome.saved && (
        // The rejection stands above it. The reason was typed in a menu that is
        // gone now, so the hand-off loses nothing.
        <ErrorNotice variant="inline" className="mt-1.5" askAgent testId="approval-card-lesson-failure"
          message={i18nT('components.approvalCard.rejected_lesson_failed', { error: lessonOutcome.error })} />
      )}
    </div>
  )
}
