/**
 * A card view of KAS-native workflow runs: one card per run with its state,
 * step progress, step tree, controls and any approvals waiting on it.
 *
 * Used by Customize > Workflows (Kiro Agent mode). Every control follows
 * `row.controls` exactly (see `kasModel.ts`): one primary button, Stop
 * separate and always confirmed, Delete only on a finished run, nothing else on
 * a finished run; the first two are buttons and the rest sit under More
 * actions (`KasRunControls.tsx`).
 */
import { useCallback } from 'react'
import { AlertTriangle, Ban, CheckCircle2, Loader2, MoreHorizontal, PauseCircle, ShieldQuestion, XCircle } from 'lucide-react'

import type { KasApproval, KasRunRow } from '../../../api/client'
import { Badge, Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { COMMAND_WRAP } from '../../../components/chat-input/commandWrap'
import { SessionRiskLine } from '../../../components/HighRiskLine'
import { openPanelView } from '../../../hooks/usePanelTabs'
import { useAppDispatch } from '../../../store'
import { openActivityToTab } from '../../../store/chatSlice'
import { useOpenChat } from '../../../hooks/useOpenChat'
import { i18nT } from '../../../i18n/t'
import {
  approvalAsker,
  approvalButtonOptions,
  approvalOptionLabel,
  approvalScopes,
  approvalsFor,
  isRejectOption,
  orderRuns,
  pauseLine,
  planStepLines,
  planTreeNodes,
  runBadge,
  runTitle,
  showNeedsYouPill,
  stepName,
  stepProgress,
  titleRepeatsCommand,
} from './kasModel'
import { KasLoopExhaustedControls, KasPauseReasonLine, KasPlanUpdateLine } from './KasParityControls'
import { KasStepsTree } from './KasStepsTree'
import { useKasRunControls } from './KasRunControls'
import type { KasRunOpener } from './KasRunSections'
import { setKasSelection } from './kasSelection'
import { useKasRunActions } from './useKasWorkflows'

/**
 * Opens a run's chat with the run, or the given step of it, shown in that
 * chat's side-panel Workflows tab, from any page. Undefined for a run no chat
 * of this dashboard parents, which has no run view to open.
 */
export function useOpenRunInChat(): (row: KasRunRow) => KasRunOpener | undefined {
  const dispatch = useAppDispatch()
  const openChat = useOpenChat()
  return useCallback(
    (row: KasRunRow) => {
      const slotKey = row.slotKey
      if (!slotKey) return undefined
      return step =>
        openChat(slotKey, () => {
          setKasSelection(slotKey, { workflowId: row.workflowId, ...step })
          // Every caller is on another page, and a chat page skips a tab request
          // made before it mounted, so the Workflows tab goes in front in the
          // chat's own strip, which a chat page shows when it mounts. Held, so a
          // tab the chat's history opens as it loads does not take the front (as
          // `openCrewSession` holds Workers).
          openPanelView(slotKey, 'workflows', { hold: true })
          // Its tab request is skipped at mount, but it opens the side panel and
          // saves it open for the chat, whose remembered state, often closed,
          // `switchSlot` has just restored.
          dispatch(openActivityToTab('workflows'))
        })
    },
    [dispatch, openChat],
  )
}

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : String(error)
}

export function KasRunList({
  runs,
  approvals,
  emptyText,
  inChat = false,
}: {
  runs: readonly KasRunRow[]
  approvals: readonly KasApproval[]
  emptyText: string
  /** The list sits in the runs' own chat (see `KasRunCard`). */
  inChat?: boolean
}) {
  // The same order as the chat panel: live first by creation, so a
  // step event never moves a row, and a live run never sits below a finished one.
  const shown = orderRuns(runs)
  if (shown.length === 0) {
    return (
      <p className="text-[12px] text-muted border border-dashed border-border rounded p-4" data-testid="kas-runs-empty">
        {emptyText}
      </p>
    )
  }
  return (
    <ul className="flex flex-col gap-2" aria-label={i18nT('apps.workflows.kas.runs')}>
      {shown.map(row => (
        <li key={row.workflowId}>
          <KasRunCard row={row} approvals={approvalsFor(approvals, row.workflowId)} inChat={inChat} />
        </li>
      ))}
    </ul>
  )
}

export function KasRunCard({
  row,
  approvals,
  inChat = false,
}: {
  row: KasRunRow
  approvals: readonly KasApproval[]
  /** Drawn inside the run's own chat: no "Open chat" or "Respond in chat"
   *  button, since the reader is already there and the question is above. */
  inChat?: boolean
}) {
  const openChat = useOpenChat()
  const openRun = useOpenRunInChat()(row)
  const { controls, failure: controlFailure } = useKasRunControls(row, {
    look: 'labeled',
    onOpenChat: inChat ? undefined : openChat,
    withDelete: true,
  })
  const badge = runBadge(row)
  const progress = stepProgress(row)
  const title = runTitle(row)

  const failure = controlFailure

  return (
    <article
      className="border border-border rounded-lg bg-bg-elevated p-3 flex flex-col gap-2"
      data-testid="kas-run-card"
      data-workflow-id={row.workflowId}
      aria-label={title}
    >
      <header className="flex flex-wrap items-center gap-2">
        <StateIcon display={row.controls.display} />
        <span className="font-semibold text-[13px] text-text-strong truncate min-w-0">{title}</span>
        <Badge variant={badge.variant} data-testid="kas-run-state">{badge.label}</Badge>
        {showNeedsYouPill(row) ? (
          <Badge variant="warn" data-testid="kas-needs-you">{i18nT('apps.workflows.kas.state_needs_you')}</Badge>
        ) : null}
        {progress ? (
          <span className="text-[12px] text-muted tabular-nums" data-testid="kas-run-progress">
            {i18nT('apps.workflows.kas.step_progress', { done: progress.done, total: progress.total })}
          </span>
        ) : null}
        <div className="ml-auto">{controls}</div>
      </header>

      {/* A run parked on its question says so in the pause line below, and one
          waiting on an approval in that approval's own title. */}
      {row.blocking && !(row.blocking.kind === 'question' ? row.pause?.reason === 'awaiting_input' : approvals.length > 0) ? (
        <p className="m-0 text-[12px] text-warn flex items-center gap-1.5">
          <AlertTriangle className="lucide-inline" />
          {row.blocking.kind === 'question'
            ? i18nT('apps.workflows.kas.waiting_question', { step: stepName(row.nodes, row.blocking.nodeId) })
            : i18nT('apps.workflows.kas.waiting_permission', { step: stepName(row.nodes, row.blocking.nodeId) })}
        </p>
      ) : null}
      {pauseLine(row) ? (
        <KasPauseReasonLine row={row} />
      ) : row.pauseReason && row.controls.display !== 'running' ? (
        <p className="m-0 text-[12px] text-muted">{row.pauseReason}</p>
      ) : null}
      <KasPlanUpdateLine row={row} testId="kas-plan-update" />
      <KasLoopExhaustedControls row={row} />

      {approvals.map(approval => (
        <KasRunApproval key={approval.key} approval={approval} asker={approvalAsker(approval, row)} />
      ))}

      {row.nodes.length > 0 ? (
        <KasStepsTree
          nodes={row.nodes}
          selectedPath={null}
          row={row}
          // Open the run's chat on that step; a run with no chat has plain rows.
          onSelect={openRun ? (nodeId, path) => openRun({ nodeId, path }) : null}
        />
      ) : null}

      {/* No hand-off: this card sits beside the recipe launch form, whose
          unfilled inputs the hand-off would unmount. */}
      <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={failure} variant="inline" />
    </article>
  )
}

function StateIcon({ display }: { display: string }) {
  switch (display) {
    case 'running':
    case 'pausing':
      return <Loader2 size={14} className="text-accent animate-spin shrink-0" aria-hidden="true" />
    case 'paused':
      return <PauseCircle size={14} className="text-warn shrink-0" aria-hidden="true" />
    case 'completed':
      return <CheckCircle2 size={14} className="text-ok shrink-0" aria-hidden="true" />
    case 'failed':
      return <XCircle size={14} className="text-danger shrink-0" aria-hidden="true" />
    default:
      return <Ban size={14} className="text-muted shrink-0" aria-hidden="true" />
  }
}

/** One of a run's permission requests with an answer call of its own: a run can
 *  hold several, and one call shared by all keeps only the latest answer's
 *  progress and failure. */
export function KasRunApproval({ approval, asker }: { approval: KasApproval; asker: string | null }) {
  const { answer } = useKasRunActions()
  return (
    <KasApprovalCard
      approval={approval}
      asker={asker}
      pending={answer.isPending}
      error={answer.error}
      onAnswer={optionId => answer.mutate({ key: approval.key, optionId })}
    />
  )
}

/** One step permission request: who asks, what kind of request it is, what it
 *  would act on, then Allow beside Reject. */
export function KasApprovalCard({
  approval,
  asker = null,
  pending,
  error = null,
  onAnswer,
}: {
  approval: KasApproval
  /** Who asks (`approvalAsker`); null while its run is not known. */
  asker?: string | null
  pending: boolean
  /** Why the last answer to this approval failed. */
  error?: unknown
  onAnswer: (optionId: string) => void
}) {
  const steps = planStepLines(approval.plan)
  // A prompt-created workflow's plan, structured: drawn as the step tree it
  // will run, above KAS's own text.
  const planNodes = approval.isPlan ? planTreeNodes(approval.plan) : []
  const planText = approval.planText ?? (typeof approval.plan?.text === 'string' ? approval.plan.text : null)
  const firstAllow = approval.options.find(o => !isRejectOption(o))
  // A cloud command that cannot be undone: the chat card's warning, and no filled allow.
  const risky = !!approval.irreversible
  const answers = approvalButtonOptions(approval.options, risky)
  // A plan handoff titles itself and shows KAS's plain-text plan verbatim; the
  // offered buttons stay as KAS sent them (a plan is never auto-approved).
  const title = approval.isPlan
    ? i18nT('apps.workflows.kas.approve_plan_title')
    : asker ? i18nT('apps.workflows.kas.waiting_permission', { step: asker }) : approval.title
  // Under a title that says who asks: a plan's run, or a step's kind of request.
  // Kiro Agent titles a shell call with its command, which the box below shows.
  const detail = !asker || approval.isPlan
    ? asker
    : titleRepeatsCommand(approval) ? i18nT('components.chatInput.approval_kind_shell') : approval.title
  // What the step would act on: its command, else the file it reads or writes,
  // which the title ("Read File") does not name.
  const subject = approval.command || approval.path
  return (
    <section
      className="rounded-md border border-warn/50 bg-warn-subtle px-3 py-2 flex flex-col gap-2"
      data-testid="kas-approval"
      data-plan={approval.isPlan ? 'true' : undefined}
      // Kiro Agent's own title and the file, so a screen reader's list of regions tells two requests of one step apart.
      aria-label={[title, ...(approval.isPlan ? [detail] : [asker && approval.title, approval.path])].filter(Boolean).join(' · ')}
    >
      <div className="flex items-start gap-1.5 text-[13px] font-semibold text-text-strong">
        <ShieldQuestion className="lucide-inline text-warn shrink-0 mt-0.5" />
        <div className="min-w-0 flex-1 break-words">
          {title}
          {detail ? <p className="m-0 text-[12px] font-normal text-muted break-words" data-testid="kas-approval-detail">{detail}</p> : null}
        </div>
        {/* Up here, so the row of answers below holds two buttons: Allow and Reject. */}
        {answers.more.length > 0 ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Btn className="border-border-strong !px-1.5 shrink-0" disabled={pending} aria-label={i18nT('apps.workflows.kas.approval_more_answers')} title={i18nT('apps.workflows.kas.approval_more_answers')} data-testid="kas-approval-more">
                <MoreHorizontal size={14} aria-hidden="true" />
              </Btn>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {answers.more.map(option => (
                <DropdownMenuItem key={option.optionId} onSelect={() => onAnswer(option.optionId)} data-option-kind={option.kind}>
                  <span className={isRejectOption(option) ? 'text-danger' : undefined}>{approvalOptionLabel(option)}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
      </div>
      {subject ? (
        <pre
          className="m-0 rounded bg-bg border border-border px-2 py-1.5 text-[12px] font-mono whitespace-pre-wrap break-all max-h-48 overflow-auto"
          data-testid="kas-approval-subject"
        >
          <code>{subject}</code>
        </pre>
      ) : null}
      {planNodes.length > 0 ? (
        <div className="rounded bg-bg border border-border px-1.5 py-1 max-h-72 overflow-auto" data-testid="kas-plan-tree">
          <KasStepsTree nodes={planNodes} selectedPath={null} onSelect={null} label={i18nT('apps.workflows.kas.plan_steps')} />
        </div>
      ) : null}
      {approval.isPlan && planText ? (
        <div>
          <p className="m-0 mb-1 text-[12px] text-muted">
            {planNodes.length > 0 ? i18nT('apps.workflows.kas.plan_text') : i18nT('apps.workflows.kas.plan_steps')}
          </p>
          <pre
            className="m-0 rounded bg-bg border border-border px-2 py-1.5 text-[12px] font-mono whitespace-pre text-text max-h-64 overflow-auto"
            data-testid="kas-plan-text"
          >
            <code>{planText}</code>
          </pre>
        </div>
      ) : planNodes.length === 0 && steps.length > 0 ? (
        <div>
          <p className="m-0 mb-1 text-[12px] text-muted">{i18nT('apps.workflows.kas.plan_steps')}</p>
          <ol className="m-0 p-0 list-none flex flex-col gap-0.5" data-testid="kas-plan-steps">
            {steps.map(step => (
              <li key={step.key} className="text-[12px] text-text" style={{ marginLeft: step.depth * 14 }}>
                {step.label}
              </li>
            ))}
          </ol>
        </div>
      ) : null}
      {risky && <SessionRiskLine softConfirm sessionAllow={approvalScopes(approval.options)} />}
      <div className="flex flex-wrap items-center gap-1.5">
        {answers.shown.map(option => (
          <Btn
            key={option.optionId}
            primary={option === firstAllow && !risky}
            danger={isRejectOption(option)}
            disabled={pending}
            onClick={() => onAnswer(option.optionId)}
            // On the warning's fill the plain border hardly shows in a dark theme.
            className={`text-left ${COMMAND_WRAP}${option === firstAllow && !risky ? '' : ' border-border-strong'}`}
            data-option-kind={option.kind}
          >
            {approvalOptionLabel(option, risky)}
          </Btn>
        ))}
      </div>
      {/* No hand-off: every surface that draws an approval holds a draft beside
          it: the launch form's inputs (Customize, Task Runner), a question
          card's picked answers (the run view, the in-chat card), or the chat's
          own composer, which this card sits above. */}
      <ErrorNotice title={i18nT('pages.chatSidebar.needsMeCard.decision_failed')} message={errorText(error)} variant="inline" />
    </section>
  )
}
