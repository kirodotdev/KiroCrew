/**
 * WorkflowRunTree — hierarchical progress tree for a dynamic-workflow run.
 *
 * Presentational component shared by:
 *   - the chat WorkflowProgressBar (expanded view above the chat input), and
 *   - the ActivityViewer "Workflows" sidebar (per-run expansion).
 *
 * Takes a full run snapshot's events plus its terminal status / result and
 * renders:
 *   - one collapsible row per PHASE with a status icon (running spinner if any
 *     of its agents are still running, ✓ if all finished ok, ✗ if any failed,
 *     a stop mark for the phase a cancel interrupted), title, and agent count.
 *   - under each phase, the AGENTS with per-agent status (spinner / ✓ / ✗, or a
 *     stop mark for an agent the run ended before it finished), their `label`
 *     (mono), the `last_tool` its latest `agent_progress` named while it runs,
 *     and the time the agent took once it has finished. Given a `runId` (the
 *     Runs list), a script step's row (`a<N>`) opens its kept transcript
 *     read-only beneath it (WorkflowStepTranscript).
 *   - a narrator log strip (most recent `log` lines) and a budget readout.
 *
 * All LLM-derived strings are sanitized via sanitizeLlmOutput. Pure event-fold
 * logic lives in ./runModel and is unit-tested.
 */
import { memo, useId, useMemo, useState } from 'react'
import { CheckCircle2, XCircle, Loader2, ChevronRight, Square, Workflow as WorkflowIcon } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { sliceCodePoints } from '../../utils/codePoints'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { redactSecrets, type ErrorReport } from '../../utils/errorReport'
import { agentState, groupByPhase, isTerminalRunStatus, latestBudget, type WfEvent } from './runModel'
import { lazyRetry } from '../lazyRetry'
import { fmtElapsed } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

// Its own chunk: only the Runs list opens a transcript, and the chat's first load carries this tree.
const WorkflowStepTranscript = lazyRetry(() => import('./WorkflowStepTranscript'), {
  layout: 'block',
  title: () => i18nT('apps.workflows.workflowRunTree.transcript_load_failed'),
  scope: 'workflow-step-transcript',
})

export interface WorkflowRunTreeProps {
  events: WfEvent[]
  /** Terminal status of the run; drives the per-phase fallback when no agents
   *  have started yet. */
  status?: 'running' | 'paused' | 'finished' | 'failed' | 'cancelled'
  /** Final result blob (only meaningful when status === 'finished'). */
  result?: unknown
  /** Execution failure or live checkpoint-storage problem. */
  error?: string | null
  /** Backend classification; absent on legacy snapshots and execution errors. */
  errorCode?: string | null
  /** Cap on rendered narrator log lines (most recent shown). Default 6. */
  maxLogs?: number
  /** The run's id: a script step's row then opens that step's transcript. */
  runId?: string
}

/**
 * Phase status. Phases are emitted in order, so a phase is COMPLETE once a later
 * phase has started — the run has moved on. Only the last (current) phase can be
 * "running". Without this, a past phase that spawned no agents (e.g. "Authoring"
 * or a "Plan" phase whose work was a single ctx.agent that already finished, or
 * pure ctx.log narration) would render as a perpetual spinner even though the run
 * is already several phases ahead.
 *
 *   - `isLast` false  → the run advanced past this phase: ok, unless one of its
 *                       agents failed (then failed) or the run ended while one of
 *                       them was still in flight (then stopped: `pipeline()` has no
 *                       barrier between stages, so a later phase can start while
 *                       this one still has work, and a check above a stopped row
 *                       would read two ways).
 *   - `isLast` true   → current phase: failed if any agent failed; otherwise a
 *                       terminal run decides it (finished → ok, failed →
 *                       failed, cancelled → stopped: the run ended inside this
 *                       phase, so the phase did not complete and a check would
 *                       claim it did); an active run shows ok once every agent
 *                       finished ok, else running (agents in flight, or none
 *                       spawned yet).
 *
 * A row a retry of the same agent id cut (`stopped`) is skipped: the retry decides.
 */
function phaseStatus(
  rows: { ok?: boolean; stopped?: boolean }[],
  runStatus: WorkflowRunTreeProps['status'],
  isLast: boolean,
): 'running' | 'ok' | 'failed' | 'stopped' {
  const agents = rows.filter(a => !a.stopped)
  if (agents.some(a => a.ok === false)) return 'failed'
  if (!isLast) {
    // A later phase started → this one is done, unless the run ended with one of
    // its agents still in flight: that row reads stopped, so the header must too.
    return isTerminalRunStatus(runStatus) && agents.some(a => a.ok === undefined) ? 'stopped' : 'ok'
  }
  // Last phase = the current one.
  if (isTerminalRunStatus(runStatus)) {
    return runStatus === 'finished' ? 'ok' : runStatus === 'failed' ? 'failed' : 'stopped'
  }
  if (agents.length > 0 && agents.every(a => a.ok === true)) return 'ok'
  return 'running'
}

const WorkflowRunTree = memo(function WorkflowRunTree({
  events,
  status,
  result,
  error,
  errorCode,
  maxLogs = 6,
  runId,
}: WorkflowRunTreeProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const noticeId = useId()
  const checkpointMessage = i18nT('apps.workflows.workflowRunTree.checkpoint_save_failed')
  const checkpointReport = useMemo<ErrorReport | undefined>(() => {
    if (status === 'failed' || !error || errorCode !== 'workflow_checkpoint_failed') return undefined
    return {
      id: noticeId,
      at: Date.now(),
      source: 'system',
      code: 'workflow_checkpoint_failed',
      message: checkpointMessage,
      detail: redactSecrets(sanitizeLlmOutput(error)),
      route: window.location.pathname,
    }
  }, [status, error, errorCode, noticeId, checkpointMessage])
  const phases = useMemo(() => groupByPhase(events), [events])
  const budget = useMemo(() => latestBudget(events), [events])
  const logLines = useMemo(
    () => events.filter(e => e.type === 'log').slice(-maxLogs),
    [events, maxLogs],
  )
  // The accessible name of the stop mark. The chat's stop card names the same
  // state (an agent stopped before it finished) with the same glyph, so the two
  // surfaces share one catalog entry rather than two spellings of one word.
  const stoppedLabel = i18nT('pages.chat.stopEventCard.stopped')

  // Phases default to expanded. Track collapsed-state by title so the user can
  // hide noisy completed phases without losing the running one.
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const toggle = (title: string) =>
    setCollapsed(s => ({ ...s, [title]: !s[title] }))
  // Steps whose transcript is open, by agent id.
  const [opened, setOpened] = useState<Record<string, boolean>>({})
  const toggleStep = (agentId: string) =>
    setOpened(s => ({ ...s, [agentId]: !s[agentId] }))

  const showEmptyHint = phases.length === 0 && logLines.length === 0
  return (
    <div className="flex flex-col gap-2">
      {budget && (
        <div className="text-[11px] text-muted tabular-nums flex items-center gap-1.5">
          <WorkflowIcon size={11} />
          {i18nT('apps.workflows.workflowRunTree.budget')} {budget.spent}
          {budget.total != null ? ` / ${budget.total}` : ''}
        </div>
      )}

      {showEmptyHint && (
        <div className="text-[11px] text-muted italic">
          {i18nT('apps.workflows.workflowRunTree.waiting_for_events')}
        </div>
      )}

      {phases.map((phase, idx) => {
        const isCollapsed = !!collapsed[phase.title]
        const ps = phaseStatus(phase.agents, status, idx === phases.length - 1)
        const title = sliceCodePoints(
          sanitizeLlmOutput(phase.title || i18nT('apps.workflows.workflowsRuns.unknown')),
          0,
          80,
        )
        return (
          <div key={phase.title} className="border border-border rounded">
            <button
              type="button"
              onClick={() => toggle(phase.title)}
              className="w-full flex items-center gap-2 px-3 py-1.5 text-[12px] font-medium border-b border-border bg-card hover:bg-bg-hover transition-colors"
              aria-expanded={!isCollapsed}
            >
              <ChevronRight
                size={12}
                className={`text-muted shrink-0 transition-transform ${isCollapsed ? '' : 'rotate-90'}`}
              />
              {ps === 'running' ? (
                <Loader2 size={12} className="text-accent animate-spin shrink-0" />
              ) : ps === 'ok' ? (
                <CheckCircle2 size={12} className="text-ok shrink-0" />
              ) : ps === 'stopped' ? (
                <Square size={12} fill="currentColor" className="text-muted shrink-0" role="img" aria-label={stoppedLabel} />
              ) : (
                <XCircle size={12} className="text-danger shrink-0" />
              )}
              <span className="truncate text-left flex-1">{title}</span>
              <span className="ml-auto text-[10px] text-muted tabular-nums shrink-0">
                {i18nT('apps.workflows.workflowRunTree.agent', { count: phase.agents.length })}
              </span>
            </button>
            {!isCollapsed && phase.agents.length > 0 && (
              <ul className="divide-y divide-border">
                {phase.agents.map((a, i) => {
                  const label = sliceCodePoints(sanitizeLlmOutput(a.label || a.agent_id), 0, 100)
                  const lastTool = a.last_tool ? sliceCodePoints(sanitizeLlmOutput(a.last_tool), 0, 60) : ''
                  const state = agentState(a, status)
                  const row = (
                    <>
                      {state === 'running' ? (
                        <Loader2 size={12} className="text-accent animate-spin shrink-0" />
                      ) : state === 'stopped' ? (
                        <Square size={12} fill="currentColor" className="text-muted shrink-0" role="img" aria-label={stoppedLabel} />
                      ) : state === 'ok' ? (
                        <CheckCircle2 size={12} className="text-ok shrink-0" />
                      ) : (
                        <XCircle size={12} className="text-danger shrink-0" />
                      )}
                      <span className="font-mono truncate">{label}</span>
                      {state === 'running' && lastTool && (
                        <span className="text-muted truncate">· {lastTool}</span>
                      )}
                      {a.elapsed_ms !== undefined && (
                        <span className="ml-auto text-[10px] text-muted tabular-nums shrink-0">
                          {fmtElapsed(a.elapsed_ms)}
                        </span>
                      )}
                    </>
                  )
                  // Only a script step (`a<N>`) keeps a transcript; a task-plan step
                  // (`taskrunner:<i>`) does not.
                  if (runId === undefined || a.agent_id.charAt(0) !== 'a') {
                    return (
                      <li key={`${a.agent_id}#${i}`} className="flex items-center gap-2 px-3 py-1.5 text-[12px]">
                        {row}
                      </li>
                    )
                  }
                  return (
                    <li key={`${a.agent_id}#${i}`}>
                      <button
                        type="button"
                        onClick={() => toggleStep(a.agent_id)}
                        aria-expanded={!!opened[a.agent_id]}
                        className="w-full flex items-center gap-2 px-3 py-1.5 text-[12px] text-left hover:bg-bg-hover transition-colors"
                      >
                        <ChevronRight
                          size={12}
                          className={`text-muted shrink-0 transition-transform ${opened[a.agent_id] ? 'rotate-90' : ''}`}
                        />
                        {row}
                      </button>
                      {opened[a.agent_id] && (
                        <WorkflowStepTranscript runId={runId} agentId={a.agent_id} running={state === 'running'} />
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
        )
      })}

      {/* narrator log strip — most recent maxLogs lines */}
      {logLines.length > 0 && (
        <div className="text-[11px] font-mono text-muted border border-border rounded p-2 max-h-32 overflow-auto">
          {logLines.map((e, i) => (
            <div key={i} className="truncate">
              · {sliceCodePoints(sanitizeLlmOutput(String(e.data?.message ?? '')), 0, 200)}
            </div>
          ))}
        </div>
      )}

      {/* terminal result / failure panel. A failed run's `error` is the backend's own
          report of the failure, so it renders through ErrorNotice — askAgent on: this
          is a status tree with nothing editable, and the chat composer draft beneath
          it is persisted per slot, so the hand-off loses nothing (same decision as the
          collapsed row and progress bar that feed this tree). */}
      {checkpointReport && (
        <>
          <ErrorNotice
            message={checkpointMessage}
            report={checkpointReport}
            askAgent
            testId="workflow-run-tree-error"
          />
          <details className="text-[13px] text-muted" data-testid="workflow-checkpoint-diagnostic">
            <summary className="cursor-pointer">{i18nT('memoryV2.view_details')}</summary>
            <pre className="mt-2 whitespace-pre-wrap break-words max-h-40 overflow-auto">{checkpointReport.detail}</pre>
          </details>
        </>
      )}
      {status !== 'failed' && error && !checkpointReport && (
        <ErrorNotice message={sliceCodePoints(sanitizeLlmOutput(error), 0, 200)} askAgent testId="workflow-run-tree-error" />
      )}
      {status === 'failed' && (
        <ErrorNotice
          message={i18nT('apps.workflows.workflowRunTree.failed_with_error', {
            error: sliceCodePoints(sanitizeLlmOutput(error || i18nT('apps.workflows.workflowRunTree.unknown_error')), 0, 200),
          })}
          askAgent
          testId="workflow-run-tree-error"
        />
      )}
      {status && status !== 'running' && status !== 'paused' && status !== 'failed' && (
        <div
          className={`text-[12px] rounded p-2 border ${
            status === 'finished' ? 'border-ok/30' : 'border-border'
          }`}
        >
          <div className="font-medium mb-1 flex items-center gap-1.5">
            {status === 'finished' ? (
              <CheckCircle2 size={12} className="text-ok" />
            ) : (
              <XCircle size={12} />
            )}
            {status === 'finished'
              ? i18nT('apps.workflows.workflowRunTree.result')
              : i18nT('apps.workflows.workflowRunTree.cancelled')}
          </div>
          {status === 'finished' && result !== undefined && (
            <pre className="font-mono text-[11px] whitespace-pre-wrap break-all max-h-40 overflow-auto">
              {sliceCodePoints(sanitizeLlmOutput(JSON.stringify(result, null, 2)), 0, 2000)}
            </pre>
          )}
        </div>
      )}
    </div>
  )
})

export default WorkflowRunTree
