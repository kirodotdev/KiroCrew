/**
 * The run and step controls Kiro Agent offers past pause / resume / stop:
 *
 *   - a parked run's reason line (transient error, retries used up, loop used
 *     up, waiting for a reply, waiting on plan approval);
 *   - the run's latest plan change (applied, rejected, dropped);
 *   - an exhausted loop's two ways out: Grant more passes (with a count) and
 *     End the loop and continue;
 *   - per step: Mark done / Mark failed on a paused step, rows of the step
 *     composer's ⋯ menu, each confirmed first; Retry on a failed one.
 *
 * Stop is the run's alone, once per run in its card or view header
 * (`KasRunControls.tsx`): a running step's row offers none. Retry (every
 * failed step) and Run again on a finished run are run controls there too.
 *
 * Every button is drawn only when the backend lists it in `run.actions` or
 * `node.actions` (see `kasModel.ts`); nothing here guesses from a status.
 */
import { useId, useState, type ReactNode, type RefObject } from 'react'
import { AlertTriangle, Check, CirclePlay, RotateCcw, X } from 'lucide-react'

import type { KasRunNode, KasRunRow } from '../../../api/client'
import { Btn, IconButton, Input } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { useComposerMoreMenuLayer } from '../../../components/chat-input/ComposerMoreMenu'
import { DropdownMenuItem } from '../../../components/ui/dropdown-menu'
import { i18nT } from '../../../i18n/t'
import {
  GRANT_DEFAULT,
  GRANT_MAX,
  exhaustedLoop,
  nodeCan,
  parseGrantCount,
  pauseLine,
  planUpdateIsWarning,
  planUpdateLine,
  stepAwaitsReply,
  stepRetryable,
} from './kasModel'
import { useKasStepMarkConfirm, type KasStepMark } from './KasStepMarkConfirm'
import { useKasParityActions } from './useKasWorkflows'

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : String(error)
}


/** The pause reasons that mean something failed. */
const FAILURE_PAUSES: ReadonlySet<string> = new Set(['transient_error', 'retries_exhausted'])

/**
 * Why the run is parked. A failure (a temporary error, a step out of retries)
 * is the error notice: the reason line its title and KAS's own detail its
 * message, or the line alone when KAS gave none. Any other reason is a status
 * line with that detail muted after it.
 */
export function KasPauseReasonLine({ row }: { row: KasRunRow }) {
  const line = pauseLine(row)
  if (!line) return null
  if (FAILURE_PAUSES.has(line.reason)) {
    return (
      <div className="min-w-0" data-testid="kas-pause-reason" data-reason={line.reason}>
        {/* No hand-off: every surface that draws this line holds a draft beside
            it: the in-chat card's question forms, the run view's step reply,
            or the launch form's inputs (Customize, Task Runner). */}
        <ErrorNotice title={line.detail ? line.text : undefined} message={line.detail ?? line.text} variant="inline" />
      </div>
    )
  }
  const warn = line.reason !== 'user'
  return (
    <p
      className={`m-0 text-[12px] flex items-start gap-1.5 min-w-0 ${warn ? 'text-warn' : 'text-muted'}`}
      data-testid="kas-pause-reason"
      data-reason={line.reason}
    >
      {warn ? <AlertTriangle size={12} className="shrink-0 mt-[2px]" aria-hidden="true" /> : null}
      <span className="min-w-0 break-words">
        {line.text}
        {line.detail ? <span className="text-muted"> · {line.detail}</span> : null}
      </span>
    </p>
  )
}

/**
 * The run's latest plan change. Applied or dropped is a status line; a
 * rejection is the error notice titled "Plan update rejected" with Kiro Agent's
 * reason as its message, or that title alone as the message when Kiro Agent
 * gave none. The run goes on with its plan as it was, so the notice is
 * `partial`.
 */
export function KasPlanUpdateLine({ row, className = '', testId }: { row: KasRunRow; className?: string; testId: string }) {
  const line = planUpdateLine(row)
  if (!line) return null
  if (planUpdateIsWarning(row)) {
    const reason = row.lastPlanUpdate?.reason?.trim() || null
    return (
      <div className={className} data-testid={testId}>
        {/* No hand-off: every surface that draws this line holds a draft beside
            it: the in-chat card's question forms, the run view's step reply,
            or the launch form's inputs (Customize, Task Runner). */}
        <ErrorNotice
          title={reason ? i18nT('apps.workflows.kas.plan_update_rejected_plain') : undefined}
          message={reason ?? line}
          variant="inline"
          impact="partial"
        />
      </div>
    )
  }
  return (
    <div className={`text-[12px] text-muted ${className}`} data-testid={testId}>
      {line}
    </div>
  )
}

/** The exhausted loop's strip: Grant N more passes, or End the loop and continue. */
export function KasLoopExhaustedControls({ row }: { row: KasRunRow }) {
  const loop = exhaustedLoop(row)
  const { step } = useKasParityActions()
  const [count, setCount] = useState(String(GRANT_DEFAULT))
  const inputId = useId()
  if (!loop || (!loop.canGrant && !loop.canEnd)) return null
  const parsed = parseGrantCount(count)
  const busy = step.isPending && step.variables?.workflowId === row.workflowId
  const grant = () => {
    if (parsed == null) return
    step.mutate({ workflowId: row.workflowId, nodeId: loop.nodeId, path: loop.path, verb: 'grant', iterations: parsed })
  }
  const end = () =>
    step.mutate({ workflowId: row.workflowId, nodeId: loop.nodeId, path: loop.path, verb: 'complete', status: 'completed' })
  return (
    <div
      className="flex flex-col gap-1.5 rounded-md border border-warn/50 bg-warn-subtle px-2.5 py-2"
      data-testid="kas-loop-exhausted"
      role="group"
      aria-label={i18nT('apps.workflows.kas.loop_exhausted_group', { loop: loop.label })}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        {loop.canGrant ? (
          <>
            <label htmlFor={inputId} className="sr-only">
              {i18nT('apps.workflows.kas.grant_count')}
            </label>
            <span className="w-16 shrink-0">
              <Input
                id={inputId}
                type="number"
                min={1}
                max={GRANT_MAX}
                step={1}
                inputMode="numeric"
                value={count}
                onChange={e => setCount(e.target.value)}
                aria-invalid={parsed == null || undefined}
                className="px-2 py-1 text-[12px] tabular-nums"
                data-testid="kas-grant-count"
              />
            </span>
            <Btn primary onClick={grant} disabled={busy || parsed == null} data-testid="kas-grant">
              <CirclePlay className="lucide-inline" /> {i18nT('apps.workflows.kas.grant_more')}
            </Btn>
          </>
        ) : null}
        {loop.canEnd ? (
          <Btn onClick={end} disabled={busy} data-testid="kas-end-loop">
            {i18nT('apps.workflows.kas.end_loop')}
          </Btn>
        ) : null}
      </div>
      {/* No hand-off: the grant count field above is a value not yet sent. */}
      <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={errorText(step.error)} variant="inline" testId="kas-parity-error" />
    </div>
  )
}

/** One mark as a row of the step composer's ⋯ menu. The menu closes on the
 *  pick, so the confirm opens through the menu's focus helper and hands focus
 *  back to the menu's ⋯ trigger when it closes. */
function KasStepMarkRow({ mark, onMark, busy, hint }: { mark: KasStepMark; onMark: (returnFocusTo: RefObject<HTMLElement | null>) => void; busy: boolean; hint?: string }) {
  const layer = useComposerMoreMenuLayer()
  const done = mark === 'completed'
  const Icon = done ? Check : X
  return (
    <DropdownMenuItem asChild disabled={busy} onSelect={() => layer.openLayer(() => onMark(layer.openerRef))}>
      <div
        title={hint}
        data-testid={done ? 'kas-mark-done' : 'kas-mark-failed'}
        className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg cursor-pointer text-left data-[disabled]:opacity-40 data-[disabled]:cursor-not-allowed"
      >
        <Icon size={14} className="w-4 shrink-0 text-muted lucide-inline" aria-hidden="true" />
        <span className="min-w-0 text-[12px] font-medium text-text">
          {done ? i18nT('apps.workflows.kas.mark_done') : i18nT('apps.workflows.kas.mark_failed')}
        </span>
      </div>
    </DropdownMenuItem>
  )
}

/**
 * Mark a paused step done or failed, so the run moves on: two rows for the
 * step composer's ⋯ menu, and what goes under its box, both from one request:
 * a failed mark's message, and the confirm each row first asks, which says
 * what the mark does (`KasStepMarkConfirm.tsx`) and sends only on its yes. The
 * confirm is drawn under the box because the menu unmounts its rows when it
 * closes. `menuRows` is null when the step can be neither marked done nor
 * failed.
 */
export function useKasStepDecision(row: KasRunRow, node: KasRunNode | null): { menuRows: ReactNode; failure: ReactNode } {
  const { step } = useKasParityActions()
  const { confirmMark, confirmDialog } = useKasStepMarkConfirm(row, node)
  // The last mark was on this step instance: the view goes from step to step,
  // and neither its progress nor its failure belongs under another one.
  const sent = step.variables
  const own = !!node && sent?.workflowId === row.workflowId && sent.nodeId === node.id && sent.path === node.path
  const failure = (
    <>
      {/* No hand-off: this sits under the step's reply composer, whose draft is not sent. */}
      <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={own ? errorText(step.error) : null} variant="inline" testId="kas-parity-error" />
      {confirmDialog}
    </>
  )
  const canDone = !!node && nodeCan(node, 'complete')
  const canFail = !!node && nodeCan(node, 'fail')
  if (!node || (!canDone && !canFail)) return { menuRows: null, failure }
  const busy = step.isPending && own
  const mark = async (status: KasStepMark, returnFocusTo: RefObject<HTMLElement | null>) => {
    if (await confirmMark(status, returnFocusTo)) step.mutate({ workflowId: row.workflowId, nodeId: node.id, path: node.path, verb: 'complete', status })
  }
  // A step waiting for a reply: the tooltip says that marking it sends none,
  // so neither row reads as answering or as picking an option.
  const hint = stepAwaitsReply(row, node) ? i18nT('apps.workflows.kas.end_step_no_reply') : undefined
  const menuRows = (
    <>
      {canDone ? <KasStepMarkRow mark="completed" onMark={opener => void mark('completed', opener)} busy={busy} hint={hint} /> : null}
      {canFail ? <KasStepMarkRow mark="failed" onMark={opener => void mark('failed', opener)} busy={busy} hint={hint} /> : null}
    </>
  )
  return { menuRows, failure }
}

/** The parts of a STEPS tree row's Retry: the button for the row's last cell,
 *  and a refused retry's message, which the tree draws on a line of its own
 *  under the row. Either is null when there is none. */
export interface KasTreeStepRetryParts {
  control: ReactNode
  failure: ReactNode
}

/** Retry on a failed step in the STEPS tree. `children` places the parts
 *  (`KasTreeStepRetryParts`): both are null when the step cannot be retried
 *  on its own, and `failure` stays null until a retry is refused. */
export function KasTreeStepControls({
  row,
  node,
  label,
  children,
}: {
  row: KasRunRow
  node: KasRunNode
  label?: string
  children: (parts: KasTreeStepRetryParts) => ReactNode
}) {
  const name = label ?? node.label
  const { retry } = useKasParityActions()
  if (!stepRetryable(row, node)) return <>{children({ control: null, failure: null })}</>
  const busy = retry.isPending && retry.variables?.nodeId === node.id && retry.variables?.workflowId === row.workflowId
  const message = errorText(retry.error)
  const control = (
    <span className="inline-flex items-center shrink-0" data-testid="kas-tree-step-controls">
      <IconButton
        aria-label={i18nT('apps.workflows.kas.retry_step_named', { step: name })}
        title={i18nT('apps.workflows.kas.retry_step')}
        onClick={() => retry.mutate({ workflowId: row.workflowId, nodeId: node.id, path: node.path })}
        disabled={busy}
        data-testid="kas-retry-step"
      >
        <RotateCcw size={12} aria-hidden="true" />
      </IconButton>
    </span>
  )
  // No hand-off: every surface that draws this tree holds a draft beside it:
  // the launch form's inputs (Customize, Task Runner), a question card's
  // picked answers (the run view, the in-chat card) or the step's reply (the
  // run view).
  const failure = message ? (
    <ErrorNotice title={i18nT('pages.overview.workflowLibrary.request_failed')} message={message} variant="inline" testId="kas-step-control-error" />
  ) : null
  return <>{children({ control, failure })}</>
}
