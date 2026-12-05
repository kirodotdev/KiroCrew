/**
 * A KAS run's detail inside the chat side panel, shaped like the Kiro IDE's
 * run view: a header (back, name, "Created by session …", done/total steps,
 * total elapsed, controls), the blocking line and any approvals, then the
 * STEPS tree as a compact full-width table ABOVE the selected step's own chat.
 * The header and tree stay put; the chat scrolls in the rest of the panel, its
 * composer at the bottom. A divider between the tree and the chat resizes them.
 */
import { useRef, useState } from 'react'
import { AlertTriangle, ArrowLeft } from 'lucide-react'

import type { KasApproval, KasQuestion, KasRunRow } from '../../../api/client'
import { IconButton } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { useAppDispatch, useAppSelector } from '../../../store'
import { requestSlotReveal, setActiveSlot } from '../../../store/chatSlice'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  defaultStep,
  findNode,
  findNodeByPath,
  isTerminalRun,
  latestStepPath,
  liveStatusLine,
  pauseLine,
  planUpdateIsWarning,
  planUpdateLine,
  questionsFor,
  runElapsedMs,
  runStepTally,
  runTitle,
  showNeedsYouPill,
  stepAwaitsReply,
} from './kasModel'
import { KasLoopExhaustedControls, KasPauseReasonLine, useKasStepDecision } from './KasParityControls'
import { KasPanelDivider } from './KasPanelDivider'
import { KasQuestionCard } from './KasQuestionCard'
import { KasRunStatusIcon, useNow } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasApprovalCard, approvalAnswerFailure } from './KasRunView'
import { KasStepChat } from './KasStepChat'
import { KasStepsTree } from './KasStepsTree'
import { useKasRunActions } from './useKasWorkflows'

/** Re-exported for the panel list, which imports it from here. */
export { KasStepsTree }

// ── Run detail ──

export function KasRunDetail({
  row,
  approvals,
  questions = [],
  slotKey,
  selectedNodeId,
  selectedPath,
  onSelectStep,
  onBack,
}: {
  row: KasRunRow
  approvals: readonly KasApproval[]
  /** Open question-tool asks (all runs; filtered to this one here). */
  questions?: readonly KasQuestion[]
  slotKey: string
  /** The step chosen by the reader, by node id (kept for older selections). */
  selectedNodeId: string | undefined
  /** The step instance chosen by the reader, by runtime path; wins over the id. */
  selectedPath?: string | undefined
  onSelectStep: (nodeId: string, path: string) => void
  onBack: () => void
}) {
  const dispatch = useAppDispatch()
  const { answer } = useKasRunActions()
  const { controls, failure: controlFailure } = useKasRunControls(row, { withDelete: true })
  const parentSlot = row.slotKey || slotKey
  const chatTitle = useAppSelector(s => {
    const slot = s.dashboard.slots.find(x => x.key === parentSlot)
    return slot?.title && slot.title !== slot.key ? slot.title : null
  })
  const now = useNow(!isTerminalRun(row))
  const panelRef = useRef<HTMLDivElement>(null)
  const cardRef = useRef<HTMLDivElement>(null)
  // The top block's dragged height; null keeps its default cap of half the panel.
  const [cardHeight, setCardHeight] = useState<number | null>(null)

  const title = runTitle(row)
  const live = liveStatusLine(row)
  const tally = runStepTally(row)
  const elapsedMs = runElapsedMs(row, now)
  // The selected instance, keyed by runtime path: the reader's own choice (by
  // path, else by node id resolved to the latest instance that ran it), else
  // the default step.
  const chosenPath =
    (selectedPath && findNodeByPath(row.nodes, selectedPath) ? selectedPath : null) ??
    (selectedNodeId ? latestStepPath(row.nodes, selectedNodeId) : null)
  const stepPath = chosenPath ?? defaultStep(row)?.path ?? null
  const step = stepPath ? findNodeByPath(row.nodes, stepPath) : null
  const stepId = step?.id ?? null
  const awaitsReply = stepAwaitsReply(row, step)
  const decision = useKasStepDecision(row, step)

  const openParentChat = () => {
    if (!parentSlot) return
    dispatch(setActiveSlot(parentSlot))
    dispatch(requestSlotReveal(parentSlot))
  }

  return (
    // Exactly the panel's height: the header and the steps tree stay at the top,
    // the step's chat scrolls in the space under them, and its composer stays at
    // the bottom (`KasStepChat`). Nothing in the panel scrolls but the chat, and
    // the tree's own block when a long run's tree takes over half the panel.
    <div ref={panelRef} className="flex-1 min-h-0 flex flex-col gap-2 min-w-0" data-testid="kas-run-detail" data-workflow-id={row.workflowId}>
      {/* Wraps: in a narrow panel the meta and controls move under the name, never past the pane. */}
      <header className="shrink-0 flex flex-wrap items-center gap-x-1.5 gap-y-1 min-w-0" data-testid="kas-run-header">
        {/* One item that never wraps: a long name truncates beside the back arrow, not on a line of its own. */}
        <div className="flex items-center gap-1.5 min-w-0" data-testid="kas-run-title-line">
          <IconButton aria-label={i18nT('apps.workflows.kas.back_to_runs')} onClick={onBack} data-testid="kas-detail-back">
            <ArrowLeft size={14} aria-hidden="true" />
          </IconButton>
          <KasRunStatusIcon display={row.controls.display} attention={row.controls.needsAttention || !!row.blocking} />
          <h3 className="m-0 text-[13px] font-mono font-semibold text-text-strong truncate min-w-0 shrink">{title}</h3>
          {showNeedsYouPill(row) ? (
            <span className="text-[11px] px-1.5 py-0 rounded bg-warn-subtle text-warn-text shrink-0" data-testid="kas-needs-you">
              {i18nT('apps.workflows.kas.state_needs_you')}
            </span>
          ) : null}
        </div>
        <span className="ml-auto flex flex-wrap items-center justify-end gap-x-2 gap-y-1 min-w-0 max-w-full" data-testid="kas-run-meta">
          {chatTitle ? (
            // A row whose title is the part that shrinks: a button is one
            // unbreakable box, so cut by the label's own ellipsis it vanished
            // whole and the label read "Created by session …".
            <span className="text-[11.5px] text-muted min-w-0 max-w-[14rem] hidden sm:inline-flex items-baseline gap-1" title={chatTitle} data-testid="kas-created-by">
              <span className="shrink-0">{i18nT('apps.workflows.kas.created_by_session_prefix')}</span>{' '}
              {parentSlot ? (
                <button
                  type="button"
                  className="min-w-0 truncate bg-transparent border-none p-0 text-accent cursor-pointer hover:underline font-medium"
                  onClick={openParentChat}
                  data-testid="kas-created-by-link"
                >
                  {chatTitle}
                </button>
              ) : (
                <span className="min-w-0 truncate text-text font-medium">{chatTitle}</span>
              )}
            </span>
          ) : null}
          {tally ? (
            <span className="text-[11.5px] text-muted tabular-nums" data-testid="kas-run-progress">
              {i18nT('apps.workflows.kas.dock_steps', tally)}
            </span>
          ) : null}
          {elapsedMs != null ? (
            <span className="text-[11.5px] text-muted tabular-nums" data-testid="kas-run-elapsed">
              {fmtElapsed(elapsedMs, { wholeSeconds: true })}
            </span>
          ) : null}
          {controls}
        </span>
      </header>
      {/* The run's card under its header: what holds the run, its asks, and the
          steps tree. At most half the panel until the divider under it is
          dragged, so a long tree scrolls in its own block and the step's chat
          keeps the rest. */}
      <div
        ref={cardRef}
        className={`shrink-0 ${cardHeight == null ? 'max-h-[50%]' : ''} overflow-y-auto flex flex-col gap-2 min-w-0`}
        style={cardHeight == null ? undefined : { height: cardHeight }}
        data-testid="kas-run-card-top"
      >
        {/* No hand-off: this view holds the step's reply draft and any question card's picked answers. */}
        <ErrorNotice message={controlFailure} variant="inline" testId="kas-control-error" />

        {live?.kind === 'blocking' ? (
          <p className="m-0 text-[12px] text-warn flex items-center gap-1.5" data-testid="kas-detail-blocking">
            <AlertTriangle size={12} className="shrink-0" aria-hidden="true" />
            <span className="min-w-0">{live.text}</span>
          </p>
        ) : pauseLine(row) ? (
          <KasPauseReasonLine row={row} />
        ) : live?.kind === 'reason' ? (
          <p className="m-0 text-[12px] text-muted">{live.text}</p>
        ) : null}

        {planUpdateLine(row) ? (
          <p
            className={`m-0 text-[12px] ${planUpdateIsWarning(row) ? 'text-warn' : 'text-muted'}`}
            data-testid="kas-detail-plan-update"
          >
            {planUpdateLine(row)}
          </p>
        ) : null}

        <KasLoopExhaustedControls row={row} />

        {questionsFor(questions, row.workflowId).map(q => (
          <KasQuestionCard key={q.key} question={q} stepLabel={findNode(row.nodes, q.nodeId)?.label ?? null} />
        ))}

        {approvals.map(approval => (
          <KasApprovalCard
            key={approval.key}
            approval={approval}
            pending={answer.isPending && answer.variables?.key === approval.key}
            error={approvalAnswerFailure(answer, approval.key)}
            onAnswer={optionId => answer.mutate({ key: approval.key, optionId })}
          />
        ))}

        {/* Tree table on top, full width; the selected step's chat below it. */}
        <section className="flex flex-col gap-1 min-w-0" aria-label={i18nT('apps.workflows.kas.steps')}>
          <KasStepsTree nodes={row.nodes} selectedPath={stepPath} onSelect={onSelectStep} row={row} />
        </section>
      </div>
      <KasPanelDivider panelRef={panelRef} cardRef={cardRef} height={cardHeight} onHeight={setCardHeight} />
      <div className="flex-1 min-h-0 flex flex-col min-w-0" data-testid="kas-step-pane">
        <KasStepChat
          // Keyed by run as well as step: the list reuses this view across runs,
          // and a reply drafted for one run's step never reaches another run's.
          key={`${row.workflowId}:${stepPath ?? ''}`}
          workflowId={row.workflowId}
          nodeId={stepId}
          path={stepPath}
          stepRunning={step?.status === 'running'}
          canReply={awaitsReply}
          chatTitle={chatTitle}
          agent={step?.agent ?? null}
          stepLabel={step?.label ?? null}
          runName={title}
          model={step?.model ?? null}
          effort={step?.effort ?? null}
          stepActions={decision.chips}
          stepActionsError={decision.failure}
        />
      </div>
    </div>
  )
}
