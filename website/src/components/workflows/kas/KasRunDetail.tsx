/**
 * A KAS run's detail inside the chat side panel, shaped like the Kiro IDE's
 * run view: a header (back, name, "Created by session …", done/total steps,
 * total elapsed, controls), the blocking line and any approvals, then the
 * STEPS tree as a compact full-width table ABOVE the selected step's own chat.
 */
import { AlertTriangle, ArrowLeft } from 'lucide-react'

import type { KasApproval, KasQuestion, KasRunRow } from '../../../api/client'
import { Btn, IconButton } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { useAppDispatch, useAppSelector } from '../../../store'
import { requestSlotReveal, setActiveSlot } from '../../../store/chatSlice'
import { fmtElapsed } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  approvalAsker,
  defaultStep,
  findNode,
  findNodeByPath,
  isTerminalRun,
  latestStepPath,
  liveStatusLine,
  nodeCan,
  pauseLine,
  questionsFor,
  runElapsedMs,
  runStepTally,
  runTitle,
  showNeedsYouPill,
  stepAwaitsReply,
  stepNeedsYou,
  withHeldAsks,
} from './kasModel'
import { KasLoopExhaustedControls, KasPauseReasonLine, KasPlanUpdateLine, KasStepDecisionButtons } from './KasParityControls'
import { useApprovalsAboveComposer } from './kasComposerCopy'
import { KasQuestionCard } from './KasQuestionCard'
import { KasRunStatusIcon, useNow } from './KasRunBits'
import { useKasRunControls } from './KasRunControls'
import { KasRunApproval } from './KasRunView'
import { KasStepChat } from './KasStepChat'
import { KasStepsTree } from './KasStepsTree'

/** Re-exported for the panel list, which imports it from here. */
export { KasStepsTree }

// ── Run detail ──

export function KasRunDetail({
  row: given,
  approvals,
  questions = [],
  slotKey,
  coversChat = false,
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
  /** This view covers the chat's composer: on a phone, and in a window too narrow for the panel beside the chat. */
  coversChat?: boolean
  /** The step chosen by the reader, by node id (kept for older selections). */
  selectedNodeId: string | undefined
  /** The step instance chosen by the reader, by runtime path; wins over the id. */
  selectedPath?: string | undefined
  onSelectStep: (nodeId: string, path: string) => void
  onBack: () => void
}) {
  const dispatch = useAppDispatch()
  const asked = questionsFor(questions, given.workflowId)
  const row: KasRunRow = { ...given, nodes: withHeldAsks(given.nodes, approvals, asked) }
  const { controls, failure: controlFailure } = useKasRunControls(row, { withDelete: true })
  const parentSlot = row.slotKey || slotKey
  // A request on screen above the chat's composer is answered there, as the in-chat card has it,
  // unless this view covers that composer.
  const aboveComposer = useApprovalsAboveComposer(parentSlot)
  const asks = approvals.filter(approval => coversChat || !aboveComposer.has(approval.key))
  const chatTitle = useAppSelector(s => {
    const slot = s.dashboard.slots.find(x => x.key === parentSlot)
    return slot?.title && slot.title !== slot.key ? slot.title : null
  })
  const now = useNow(!isTerminalRun(row))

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
  const needsYou = stepNeedsYou(row, step)

  const openParentChat = () => {
    if (!parentSlot) return
    dispatch(setActiveSlot(parentSlot))
    dispatch(requestSlotReveal(parentSlot))
  }

  return (
    <div className="flex flex-col gap-2 min-w-0" data-testid="kas-run-detail" data-workflow-id={row.workflowId}>
      {/* Wraps: in a narrow panel the meta and controls move under the name, never past the pane. */}
      <header className="flex flex-wrap items-center gap-x-1.5 gap-y-1 min-w-0" data-testid="kas-run-header">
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
      {/* On a line of its own: the header's group already holds the run's two controls. */}
      {chatTitle ? (
        <p className="m-0 text-[11.5px] text-muted truncate min-w-0" data-testid="kas-created-by">
          {i18nT('apps.workflows.kas.created_by_session_prefix')}{' '}
          {parentSlot ? (
            <Btn
              type="button"
              className="inline-block p-0 border-0 rounded-none text-[length:inherit] text-accent font-medium hover:underline hover:bg-transparent transition-none active:scale-100"
              onClick={openParentChat}
              data-testid="kas-created-by-link"
            >
              {chatTitle}
            </Btn>
          ) : (
            <span className="text-text font-medium">{chatTitle}</span>
          )}
        </p>
      ) : null}
      {/* No hand-off: this view holds the step's reply draft and any question card's picked answers. */}
      <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={controlFailure} variant="inline" testId="kas-control-error" />

      {/* A request drawn below says who asks in its own title. */}
      {live?.kind === 'blocking' && !(row.blocking?.kind === 'permission' && asks.length > 0) ? (
        <p className="m-0 text-[12px] text-warn-text flex items-center gap-1.5" data-testid="kas-detail-blocking">
          <AlertTriangle size={12} className="shrink-0" aria-hidden="true" />
          <span className="min-w-0">{live.text}</span>
        </p>
      ) : pauseLine(row) ? (
        <KasPauseReasonLine row={row} />
      ) : live?.kind === 'reason' ? (
        <p className="m-0 text-[12px] text-muted">{live.text}</p>
      ) : null}

      <KasPlanUpdateLine row={row} testId="kas-detail-plan-update" />

      <KasLoopExhaustedControls row={row} />

      {asked.map(q => (
        <KasQuestionCard key={q.key} question={q} stepLabel={findNode(row.nodes, q.nodeId)?.label ?? null} />
      ))}

      {asks.map(approval => (
        <KasRunApproval key={approval.key} approval={approval} asker={approvalAsker(approval, row)} />
      ))}

      {/* Tree table on top, full width; the selected step's chat below it. */}
      <section className="flex flex-col gap-1 min-w-0" aria-label={i18nT('apps.workflows.kas.steps')}>
        <KasStepsTree nodes={row.nodes} selectedPath={stepPath} onSelect={onSelectStep} row={row} />
      </section>
      <div className="min-w-0 border-t border-border pt-3">
        <KasStepChat
          // Keyed by run as well as step: the list reuses this view across runs,
          // and a reply drafted for one run's step never reaches another run's.
          key={`${row.workflowId}:${stepPath ?? ''}`}
          workflowId={row.workflowId}
          nodeId={stepId}
          path={stepPath}
          stepRunning={step?.status === 'running'}
          stepStatus={step?.status ?? null}
          canReply={awaitsReply}
          needsYou={needsYou}
          needsApproval={step?.waitingFor === 'approval'}
          // The view follows the step that waits; once a reply is begun it stays on
          // that reply's step, or the draft would go when another step starts to wait.
          onDraft={chosenPath == null && stepId && stepPath ? () => onSelectStep(stepId, stepPath) : undefined}
          opened={chosenPath != null}
          chatTitle={chatTitle}
          agent={step?.agent ?? null}
          stepLabel={step?.label ?? null}
          runName={title}
          model={step?.model ?? null}
          effort={step?.effort ?? null}
          stepActions={
            step && (nodeCan(step, 'complete') || nodeCan(step, 'fail')) ? <KasStepDecisionButtons row={row} node={step} /> : null
          }
        />
      </div>
    </div>
  )
}
