/**
 * The run and step controls Kiro Agent offers past pause / resume / stop:
 *
 *   - a parked run's reason line (transient error, retries used up, loop used
 *     up, waiting for a reply, waiting on plan approval);
 *   - an exhausted loop's two ways out: Grant more passes (with a count) and
 *     End the loop and continue;
 *   - per step: Mark done / Mark failed on a paused step, each confirmed
 *     first, Retry on a failed one.
 *
 * Stop is the run's alone, once per run in its card or view header
 * (`KasRunControls.tsx`): a running step's row offers none. Retry (every
 * failed step) and Run again on a finished run are run controls there too.
 *
 * Every button is drawn only when the backend lists it in `run.actions` or
 * `node.actions` (see `kasModel.ts`); nothing here guesses from a status.
 */
import { useId, useState, type ReactNode } from 'react'
import { AlertTriangle, Check, CirclePlay, RotateCcw, X } from 'lucide-react'

import type { KasRunNode, KasRunRow } from '../../../api/client'
import { Btn, IconButton, Input } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { Glass } from '../../../components/Glass'
import { i18nT } from '../../../i18n/t'
import { GRANT_DEFAULT, GRANT_MAX, exhaustedLoop, nodeCan, parseGrantCount, pauseLine, stepAwaitsReply, stepRetryable } from './kasModel'
import { useKasStepMarkConfirm, type KasStepMark } from './KasStepMarkConfirm'
import { useKasParityActions } from './useKasWorkflows'

function errorText(error: unknown): string | null {
  if (!error) return null
  return error instanceof Error ? error.message : String(error)
}


/** Why the run is parked, with KAS's own detail muted after it. */
export function KasPauseReasonLine({ row }: { row: KasRunRow }) {
  const line = pauseLine(row)
  if (!line) return null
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
      <ErrorNotice message={errorText(step.error)} variant="inline" testId="kas-parity-error" />
    </div>
  )
}

/** The composer chip recipe Mark done and Mark failed share with the chat's
 *  conductor mode chip: grey at rest, the text colour on hover. */
const DECISION_CHIP =
  'inline-flex items-center gap-1.5 shrink-0 rounded-lg border px-3 py-1 text-[12px] font-semibold transition-colors cursor-pointer text-muted disabled:cursor-default disabled:opacity-60'

/**
 * Mark a paused step done or failed, so the run moves on: two chips for the
 * step composer's control row, and a failed mark's message for under its box,
 * both from one request. Each chip first asks the confirm that says what the
 * mark does (`KasStepMarkConfirm.tsx`) and sends only on its yes. The chips sit
 * inside the composer's form, so each is `type="button"`: a submit would also
 * send the reply draft. `chips` is null when the step can be neither marked
 * done nor failed.
 */
export function useKasStepDecision(row: KasRunRow, node: KasRunNode | null): { chips: ReactNode; failure: ReactNode } {
  const { step } = useKasParityActions()
  const { confirmMark, confirmDialog } = useKasStepMarkConfirm(row, node)
  // No hand-off: this sits under the step's reply composer, whose draft is not sent.
  const failure = <ErrorNotice message={errorText(step.error)} variant="inline" testId="kas-parity-error" />
  const canDone = !!node && nodeCan(node, 'complete')
  const canFail = !!node && nodeCan(node, 'fail')
  if (!node || (!canDone && !canFail)) return { chips: null, failure }
  const busy = step.isPending && step.variables?.workflowId === row.workflowId && step.variables?.nodeId === node.id
  const mark = async (status: KasStepMark) => {
    if (await confirmMark(status)) step.mutate({ workflowId: row.workflowId, nodeId: node.id, path: node.path, verb: 'complete', status })
  }
  // A step waiting for a reply: the tooltip says that marking it sends none,
  // so neither chip reads as answering or as picking an option.
  const hint = stepAwaitsReply(row, node) ? i18nT('apps.workflows.kas.end_step_no_reply') : undefined
  const chips = (
    <span className="inline-flex items-center gap-0.5 shrink-0" data-testid="kas-step-decision">
      {canDone ? (
        <Glass as="button" variant="chip" radius={8} type="button" onClick={() => void mark('completed')} disabled={busy} title={hint} className={`${DECISION_CHIP} hover:text-text`} data-testid="kas-mark-done">
          <Check size={13} className="shrink-0" aria-hidden="true" />
          {i18nT('apps.workflows.kas.mark_done')}
        </Glass>
      ) : null}
      {canFail ? (
        <Glass as="button" variant="chip" radius={8} type="button" onClick={() => void mark('failed')} disabled={busy} title={hint} className={`${DECISION_CHIP} hover:text-danger-text`} data-testid="kas-mark-failed">
          <X size={13} className="shrink-0" aria-hidden="true" />
          {i18nT('apps.workflows.kas.mark_failed')}
        </Glass>
      ) : null}
      {confirmDialog}
    </span>
  )
  return { chips, failure }
}

/** The small per-step control in the STEPS tree: Retry on a failed step. A
 *  failed retry's message takes the row's full width under it, so the row that
 *  holds this wraps (`flex-wrap`). */
export function KasTreeStepControls({ row, node, label }: { row: KasRunRow; node: KasRunNode; label?: string }) {
  const name = label ?? node.label
  const { retry } = useKasParityActions()
  if (!stepRetryable(row, node)) return null
  const busy = retry.isPending && retry.variables?.nodeId === node.id && retry.variables?.workflowId === row.workflowId
  return (
    <>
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
      {/* No hand-off: every surface that draws this tree holds a draft beside
          it: the launch form's inputs (Customize, Task Runner), a question
          card's picked answers (the run view, the in-chat card) or the step's
          reply (the run view). */}
      <ErrorNotice message={errorText(retry.error)} variant="inline" className="basis-full pl-5" testId="kas-step-control-error" />
    </>
  )
}
